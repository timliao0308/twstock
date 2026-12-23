from __future__ import annotations

import sys
import time
from datetime import date, timedelta
from pathlib import Path

import twstock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from etl.cli import parse_int_arg, resolve_codes
from etl.db import connect

DEFAULT_INITIAL_LOOKBACK_MONTHS = 13
SLEEP_BETWEEN_CODES = 1.0  # 對證交所禮貌一點（自適應節流的起點，見 _RateLimiter）
RETRY_FAILED_WAIT_SEC = 60.0  # 失敗檔重試前的等待。**不能太短** —— 主要失敗原因是
# TWSE 速率封鎖（見下），5 秒根本等不到解封，重試整輪照樣全滅。

# ── TWSE 速率封鎖的自適應節流（2026-08）────────────────────────────
# 症狀：2026-08-18 起每日 679 檔只成功 ~240，錯誤全是
# `Expecting value: line 1 column 1 (char 0)` —— twstock 對 TWSE 的 JSON 端點
# 收到非 JSON（被擋時回 HTML/空白）。log 顯示前 15 檔正常，之後長段連續失敗、
# 中間偶爾放行，是典型的 IP 級速率封鎖 + 滑動窗口。固定 1 秒間隔已經不夠。
#
# 對策是自適應而不是把間隔調死：撞到封鎖就把間隔加倍並暫停一段時間，連續成功
# 一定次數後再慢慢降回來。這樣平常日跑得快，被擋時能自己退讓，不必人工調參。
RL_SLEEP_MAX = 8.0          # 間隔上限（再高整輪會超過 STEP_TIMEOUT）
RL_BLOCK_PAUSE_SEC = 45.0   # 判定被擋時的額外暫停
RL_BLOCK_PAUSE_MAX = 180.0
RL_DECAY_AFTER_OK = 20      # 連續成功幾檔後把間隔往回調


class _RateLimiter:
    """自適應間隔：被 TWSE 擋就退讓，順利就慢慢加速。"""

    def __init__(self) -> None:
        self.sleep = SLEEP_BETWEEN_CODES
        self.pause = RL_BLOCK_PAUSE_SEC
        self.ok_streak = 0
        self.blocks = 0

    @staticmethod
    def looks_blocked(exc: Exception) -> bool:
        """TWSE 擋掉時 twstock 會在 `.json()` 上炸 JSONDecodeError。
        訊息長這樣：`Expecting value: line 1 column 1 (char 0)`。"""
        msg = str(exc)
        return isinstance(exc, ValueError) and (
            "Expecting value" in msg or "line 1 column 1" in msg
        )

    def on_success(self) -> None:
        self.ok_streak += 1
        if self.ok_streak >= RL_DECAY_AFTER_OK and self.sleep > SLEEP_BETWEEN_CODES:
            self.sleep = max(SLEEP_BETWEEN_CODES, self.sleep / 2)
            self.pause = max(RL_BLOCK_PAUSE_SEC, self.pause / 2)
            self.ok_streak = 0
            print(f"    ↓ 節流放鬆：間隔 {self.sleep:.1f}s")

    def on_blocked(self) -> None:
        self.ok_streak = 0
        self.blocks += 1
        self.sleep = min(RL_SLEEP_MAX, max(self.sleep, 0.5) * 2)
        print(
            f"    ⚠ 疑似 TWSE 速率封鎖（第 {self.blocks} 次）："
            f"暫停 {self.pause:.0f}s，間隔提高到 {self.sleep:.1f}s"
        )
        time.sleep(self.pause)
        self.pause = min(RL_BLOCK_PAUSE_MAX, self.pause * 1.5)


def latest_date_in_db(conn, code: str) -> date | None:
    row = conn.execute(
        "SELECT MAX(date) FROM price_daily WHERE code = ?", (code,)
    ).fetchone()
    if row and row[0]:
        return date.fromisoformat(row[0])
    return None


def earliest_date_in_db(conn, code: str) -> date | None:
    row = conn.execute(
        "SELECT MIN(date) FROM price_daily WHERE code = ?", (code,)
    ).fetchone()
    if row and row[0]:
        return date.fromisoformat(row[0])
    return None


def fetch_start_for(code: str, conn, lookback_months: int) -> date:
    last = latest_date_in_db(conn, code)
    if last is None:
        today = date.today()
        return (today - timedelta(days=lookback_months * 31)).replace(day=1)
    # 從最後一天的同月份開始，後續用 INSERT OR IGNORE 過濾掉重複
    return last.replace(day=1)


def upsert_bars(conn, code: str, bars, min_date: date) -> int:
    # twstock 偶爾會回傳暫停交易日的 placeholder bar（OHLC 全 None、volume=0）。
    # 這種 row 進 DB 後，後續分析會在 min/sum 上爆 TypeError，先濾掉。
    rows = [
        (
            code,
            b.date.date().isoformat(),
            b.open,
            b.high,
            b.low,
            b.close,
            int(b.capacity),
        )
        for b in bars
        if b.date.date() >= min_date
        and b.open is not None
        and b.high is not None
        and b.low is not None
        and b.close is not None
    ]
    if not rows:
        return 0
    cur = conn.executemany(
        """
        INSERT OR IGNORE INTO price_daily
            (code, date, open, high, low, close, volume)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    return cur.rowcount


def iter_months(start: date, end: date):
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        yield y, m
        m += 1
        if m > 12:
            m = 1
            y += 1


# twstock 內建的 market 欄位會過期：股票**從上櫃轉上市（轉板）**後，twstock 仍記為
# 「上櫃」→ `twstock.Stock()` 一直打 TPEx 端點 → 永遠回 0 筆。而**回 0 筆不是例外**，
# 所以主迴圈算它成功、failed_codes 是空的，價格就這樣靜默地停在轉板那天。
#   實證 2026-08：5236 凌陽創新 2026-07-14 公告「初次上市暨終止上櫃買賣」，
#   之後 DB 卡在 07-15 整整 20 天，ETL 從頭到尾 0 failed。
# 修法：market 以 `stock_universe`（FinMind，季度 refresh）為準覆寫 twstock 的判斷；
# universe 沒有該檔時才退回 twstock 自己的。
_MARKET_CACHE: dict[str, str] = {}


def _build_stock(conn, code: str):
    """建 twstock.Stock，並用 stock_universe.market 覆寫 fetcher（處理轉板）。"""
    stock = twstock.Stock(code)
    if not _MARKET_CACHE:
        try:
            for sid, mkt in conn.execute(
                "SELECT stock_id, market FROM stock_universe WHERE market IS NOT NULL"
            ).fetchall():
                _MARKET_CACHE[sid] = (mkt or "").lower()
        except Exception:
            _MARKET_CACHE["__failed__"] = "1"
    mkt = _MARKET_CACHE.get(code)
    if mkt in ("twse", "tpex"):
        from twstock.stock import TPEXFetcher, TWSEFetcher
        want = TWSEFetcher if mkt == "twse" else TPEXFetcher
        if not isinstance(stock.fetcher, want):
            stock.fetcher = want()
    return stock


def _flip_market_stock(code: str):
    """回一個「用另一個市場端點」的 Stock，給補抓時最後一搏用。"""
    from twstock.stock import TPEXFetcher, TWSEFetcher
    stock = twstock.Stock(code)
    stock.fetcher = TPEXFetcher() if isinstance(stock.fetcher, TWSEFetcher) else TWSEFetcher()
    return stock


def update_one(
    conn, code: str, backfill: bool = False,
    lookback_months: int = DEFAULT_INITIAL_LOOKBACK_MONTHS,
    gap_only: bool = False,
) -> tuple[int, date | None, date | None]:
    """抓一檔的價格。

    三種模式：
      * incremental（預設）—— 從 DB 最新日往後補。
      * backfill —— 從 `lookback_months` 前逐月重抓到今天。
      * gap_only —— **只補 DB 現有最早日期之前的缺口**。回測需要更長的歷史時
        用這個：`--backfill` 會把已經有的月份整批重抓一遍（現況 29 個月），
        純浪費時間；缺口模式只打真正缺的那幾個月。
    """
    today = date.today()
    if backfill or gap_only:
        start = (today - timedelta(days=lookback_months * 31)).replace(day=1)
    else:
        start = fetch_start_for(code, conn, lookback_months)
    # 用 _build_stock 而非 twstock.Stock：market 以 stock_universe 為準覆寫，
    # 否則上櫃轉上市的股票會一直打錯端點、回 0 筆（見上方轉板註解）。
    # 原本 backfill 路徑漏了這層，等於 backfill 抓不到轉板股。
    stock = _build_stock(conn, code)

    if backfill or gap_only:
        end = today
        if gap_only:
            earliest = earliest_date_in_db(conn, code)
            if earliest is not None:
                # 用「月」granularity 比對：補完後 earliest 通常是該月的第一個
                # 交易日（例 start=2020-11-01 vs earliest=2020-11-02），用日比
                # 會永遠判定成還沒補完、每次重跑都整段重抓。
                if earliest.replace(day=1) <= start:
                    return 0, None, None      # 缺口已補齊，直接跳過
                end = earliest                # 含該月（可能是不完整的一個月）
        # 月一月補抓，避免 fetch_from 在中途失敗導致整段缺
        all_bars = []
        for y, m in iter_months(start, end):
            try:
                month_bars = stock.fetch(y, m)
                if month_bars:
                    all_bars.extend(month_bars)
                time.sleep(0.5)
            except Exception as e:
                print(f"    {code} {y}-{m:02d} fetch failed: {e}")
        bars = all_bars
    else:
        bars = stock.fetch_from(start.year, start.month)

    bars = [b for b in bars if b.date.date() >= start]
    if not bars:
        return 0, None, None
    inserted = upsert_bars(conn, code, bars, min_date=start)
    return inserted, bars[0].date.date(), bars[-1].date.date()


def recover_stale_latest(
    conn, codes: list[str], lookback_months: int
) -> tuple[int, int, list[str]]:
    """補抓「報成功但其實缺最新交易日」的檔。

    根因：twstock 偶爾會回傳 bars 但靜默漏掉最近一個交易日（known quirk），主迴圈
    沒丟例外 → 算成功 → failed retry 也救不到（它只重試明確失敗的）。結果個股價格圖
    卡在前一交易日（2026-06 2404 / 6176 案例）。

    這裡在主迴圈 + failed retry 都跑完後，拿「系統最新交易日」（= 全表 MAX(date)，
    此時已被多數成功檔推到最新）當 target，對本次 scope 內 MAX(date) 仍落後 target 的
    檔再增量抓一次。re-fetch 通常就拿得到那根被漏掉的 bar（實證 transient）。仍落後的
    （真的停牌 / 當天無交易）回傳給 caller 記錄，不重複重試、不無限迴圈。
    """
    from etl.etl_calendar import latest_trading_day

    target = latest_trading_day(conn)
    if not target:
        return 0, 0, []

    stale = []
    for code in codes:
        last = latest_date_in_db(conn, code)
        if last is None or last.isoformat() < target:
            stale.append(code)
    if not stale:
        return 0, 0, []

    print("-" * 80)
    print(f"Post-check: {len(stale)} code(s) 落後最新交易日 {target}，補抓一次…")
    recovered = 0
    recovered_rows = 0
    still_stale: list[str] = []
    for i, code in enumerate(stale, 1):
        try:
            inserted, _first, last = update_one(
                conn, code, backfill=False, lookback_months=lookback_months
            )
            recovered_rows += inserted
            now_last = latest_date_in_db(conn, code)
            if now_last and now_last.isoformat() >= target:
                recovered += 1
                print(f"[post {i}/{len(stale)}] {code:<6} +{inserted:>4} rows  -> {now_last}")
            else:
                # 最後一搏：換另一個市場端點再試一次。universe 也還沒反映轉板時，
                # 這是唯一能自動救回來的路（否則會靜默卡住直到有人發現）。
                flipped = 0
                try:
                    alt = _flip_market_stock(code)
                    start = fetch_start_for(code, conn, lookback_months)
                    bars = [b for b in alt.fetch_from(start.year, start.month)
                            if b.date.date() >= start]
                    if bars:
                        flipped = upsert_bars(conn, code, bars, min_date=start)
                        recovered_rows += flipped
                        now_last = latest_date_in_db(conn, code)
                except Exception:
                    pass
                if flipped and now_last and now_last.isoformat() >= target:
                    recovered += 1
                    print(f"[post {i}/{len(stale)}] {code:<6} +{flipped:>4} rows（換市場端點救回，疑似轉板）-> {now_last}")
                else:
                    still_stale.append(code)
                    print(f"[post {i}/{len(stale)}] {code:<6} 仍落後（最新 {now_last}，可能停牌/當天無交易）")
        except Exception as e:
            still_stale.append(code)
            print(f"[post {i}/{len(stale)}] {code:<6} 補抓失敗: {e}")
        if i < len(stale):
            time.sleep(SLEEP_BETWEEN_CODES)
    return recovered, recovered_rows, still_stale


def parse_codes_arg(argv: list[str]) -> list[str] | None:
    """Look for `--codes 1234,5678` and return the parsed list, or None."""
    for i, a in enumerate(argv):
        if a == "--codes" and i + 1 < len(argv):
            return [c.strip() for c in argv[i + 1].split(",") if c.strip()]
        if a.startswith("--codes="):
            return [c.strip() for c in a.split("=", 1)[1].split(",") if c.strip()]
    return None


def main() -> int:
    from etl import run_log
    run_id = run_log.start_run("prices", source="twstock")

    backfill = "--backfill" in sys.argv
    gap_only = "--backfill-gap" in sys.argv
    lookback_months = parse_int_arg(sys.argv, "--lookback-months", DEFAULT_INITIAL_LOOKBACK_MONTHS)
    if "--codes-in-db" in sys.argv:
        # scope = price_daily 現有的全部代號。回測用的 universe 就是這一份，
        # 補歷史時要補的也正是這些，不必去碰 universe 裡沒抓過價的股票。
        _c = connect()
        codes = [r[0] for r in _c.execute("SELECT DISTINCT code FROM price_daily ORDER BY code")]
        _c.close()
        print(f"  [codes-in-db] {len(codes)} codes 取自 price_daily")
    else:
        codes = resolve_codes(sys.argv, parse_codes_arg)
    # 把家庭實際持股（portfolio_holdings，含 ETF / 主動型 ETF）也納入抓價 scope。
    # watchlist 多為個股、--from-universe 只含 common 股 → 兩者都不含 ETF，但持股頁要顯示
    # ETF 價/損益，且 0050 這種被移出 watchlist 的 ETF 會停更。--codes 顯式指定時尊重原樣、不加。
    if parse_codes_arg(sys.argv) is None and "--codes-in-db" not in sys.argv:
        from etl.db import load_portfolio_codes
        held = load_portfolio_codes()
        if held:
            before = len(codes)
            codes = sorted(set(codes) | set(held))
            print(f"  [portfolio] +{len(codes) - before} 持股代號納入抓價（含 ETF）")
    if not codes:
        print("no codes to update (watchlist empty / --codes blank / universe empty)")
        run_log.finish_run(run_id, "error", returncode=1, error_msg="no codes")
        return 1

    conn = connect()
    mode = ("BACKFILL-GAP (只補現有最早日之前)" if gap_only
            else "BACKFILL (month-by-month)" if backfill else "incremental")
    print(f"Updating {len(codes)} codes [{mode}, lookback={lookback_months}m] -> {Path(conn.execute('PRAGMA database_list').fetchone()[2]).name}")
    print("-" * 80)

    total_inserted = 0
    failed_codes: list[str] = []
    succeeded = 0
    limiter = _RateLimiter()
    try:
        for i, code in enumerate(codes, 1):
            try:
                inserted, first, last = update_one(
                    conn, code, backfill=backfill,
                    lookback_months=lookback_months, gap_only=gap_only)
                total_inserted += inserted
                succeeded += 1
                limiter.on_success()
                print(
                    f"[{i}/{len(codes)}] {code:<6} "
                    f"+{inserted:>4} rows  "
                    f"range={first} ~ {last}"
                )
            except Exception as e:
                failed_codes.append(code)
                print(f"[{i}/{len(codes)}] {code:<6} ERROR: {e}")
                if limiter.looks_blocked(e):
                    limiter.on_blocked()
            if i < len(codes):
                time.sleep(limiter.sleep)

        # ── 失敗檔當天 retry 一次 ──
        # twstock 偶發 transient 失敗（timeout / 暫時拒絕），不重試就要等隔天增量才補、
        # 個股頁價格會卡一天（2330 2026-06-01 案例）。這裡對失敗檔做一輪重試，先等
        # RETRY_FAILED_WAIT_SEC 讓 transient 緩解。仍失敗的（如已下市 / twstock 永久缺碼）
        # 才留在 failed_codes。
        if failed_codes:
            retry_targets = failed_codes
            failed_codes = []
            print("-" * 80)
            print(f"Retrying {len(retry_targets)} failed code(s) once after {RETRY_FAILED_WAIT_SEC:.0f}s…")
            time.sleep(RETRY_FAILED_WAIT_SEC)
            limiter.sleep = min(RL_SLEEP_MAX, max(limiter.sleep, 2.0))
            for i, code in enumerate(retry_targets, 1):
                try:
                    inserted, first, last = update_one(
                        conn, code, backfill=backfill,
                        lookback_months=lookback_months, gap_only=gap_only
                    )
                    total_inserted += inserted
                    succeeded += 1
                    print(f"[retry {i}/{len(retry_targets)}] {code:<6} +{inserted:>4} rows  range={first} ~ {last}")
                except Exception as e:
                    failed_codes.append(code)
                    print(f"[retry {i}/{len(retry_targets)}] {code:<6} STILL FAILED: {e}")
                if i < len(retry_targets):
                    time.sleep(SLEEP_BETWEEN_CODES)

        # ── Post-check：補抓「報成功但缺最新交易日」的檔 ──
        # backfill 模式已逐月補齊、仍缺即真缺，re-fetch 無益 → 只在 incremental 跑。
        still_stale: list[str] = []
        if not backfill and not gap_only:
            recovered, recovered_rows, still_stale = recover_stale_latest(
                conn, codes, lookback_months
            )
            total_inserted += recovered_rows
            if recovered or still_stale:
                print(f"Post-check 補回 {recovered} 檔（+{recovered_rows} rows）；仍落後 {len(still_stale)} 檔。")

        total_rows = conn.execute("SELECT COUNT(*) FROM price_daily").fetchone()[0]
        print("-" * 80)
        print(f"Inserted this run: {total_inserted}  |  Total rows in DB: {total_rows}")
        # 2026-08：原本無條件 "success" —— 8/18 起每天 433/679 檔抓不到價格，
        # /etl-monitor 卻一路綠燈，十天沒人發現。有失敗就要看得見。
        run_log.finish_run(
            run_id,
            "success" if not failed_codes else "partial",
            returncode=0,
            rows_inserted=total_inserted,
            codes_attempted=len(codes),
            codes_succeeded=succeeded,
            failed_codes=failed_codes,
            error_msg=(
                None if not failed_codes
                else f"{len(failed_codes)}/{len(codes)} codes failed"
                     + (f"（疑似 TWSE 速率封鎖 {limiter.blocks} 次）" if limiter.blocks else "")
            ),
        )
        return 0
    except Exception as e:
        run_log.finish_run(
            run_id, "error",
            returncode=1,
            error_msg=str(e),
            rows_inserted=total_inserted,
            codes_attempted=len(codes),
            codes_succeeded=succeeded,
            failed_codes=failed_codes,
        )
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
