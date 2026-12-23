"""ETL run history logger.

每支 ETL 在 main() 開始時呼叫 start_run()、結束（成功或失敗）時呼叫 finish_run()。
寫入 `etl_runs` 表（schema 在 etl/db.py）。

triggered_by 來源：環境變數 ETL_TRIGGERED_BY
- launchd wrapper script export 'cron'
- api/jobs.py 的 JobRunner subprocess Popen env 設 'manual'
- CLI 直跑 → 'unknown'

設計重點：
- 所有 helper 用 try/except 包，**記錄失敗永遠不能讓真正 ETL 跑掉的事被中斷**
- 寫小一點：log_tail / finmind_waits 暫不填（Phase 1）
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import traceback
from datetime import datetime
from typing import Optional

from etl.db import connect


def _safe(name: str):
    """Decorator：包住 logger，呼叫失敗時印 stderr 但不 raise。"""
    def deco(fn):
        def wrapper(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except Exception as e:
                print(f"[run_log:{name}] WARN {e}", file=sys.stderr)
                traceback.print_exc(file=sys.stderr)
                return None
        return wrapper
    return deco


RETENTION_DAYS = 90


def _boot_time() -> Optional[datetime]:
    """系統開機時間（macOS：sysctl kern.boottime）。拿來判「這筆 running row 是不是
    在上次開機前就啟動的」—— 若是，process 不可能跨重開機存活，必為孤兒。
    解析失敗（非 macOS / 格式變動）回 None，reconcile 會退回只靠 pid 存活判定。"""
    try:
        out = subprocess.check_output(
            ["sysctl", "-n", "kern.boottime"], text=True, stderr=subprocess.DEVNULL
        )
        # 形如：{ sec = 1780580865, usec = 616417 } Thu Jun  4 21:47:45 2026
        m = re.search(r"sec\s*=\s*(\d+)", out)
        if m:
            return datetime.fromtimestamp(int(m.group(1)))
    except Exception:
        return None
    return None


def _pid_alive(pid: int) -> bool:
    """signal 0 探測：process 還在 → True；已結束（ESRCH）→ False。
    EPERM（存在但無權限）視為還活著（保守，不誤殺）。"""
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True


@_safe("reconcile_orphans")
def reconcile_orphans(conn) -> int:
    """把「卡在 status='running' 但 process 其實已死」的 etl_runs row 標成 'interrupted'。

    判準（任一成立即視為孤兒）：
      1. started_at 早於系統開機時間 → 不可能跨重開機存活（解決「跑到一半被重開」）。
      2. 有記 pid、且該 pid 已不存在 → 同次開機內被 watchdog timeout / crash 砍掉。

    保守原則：boot_time 解析不到時只用規則 2；pid 為 NULL（舊資料）且規則 1 不成立時
    不動它（寧可漏標也不誤殺正在跑的 run）。每次 start_run 開頭呼叫一次。回傳被標的列數。
    """
    boot = _boot_time()
    my_pid = os.getpid()
    rows = conn.execute(
        "SELECT id, started_at, pid FROM etl_runs WHERE status = 'running'"
    ).fetchall()

    orphan_ids = []
    for rid, started_at, pid in rows:
        is_orphan = False
        if boot is not None and started_at:
            try:
                if datetime.fromisoformat(started_at) < boot:
                    is_orphan = True
            except ValueError:
                pass
        if not is_orphan and pid is not None and pid != my_pid and not _pid_alive(pid):
            is_orphan = True
        if is_orphan:
            orphan_ids.append(rid)

    if orphan_ids:
        now = datetime.now().isoformat(timespec="seconds")
        conn.executemany(
            "UPDATE etl_runs SET status='interrupted', finished_at=?, "
            "error_msg=COALESCE(error_msg, 'interrupted: process died before finish (reboot / watchdog)') "
            "WHERE id=?",
            [(now, rid) for rid in orphan_ids],
        )
        conn.commit()
    return len(orphan_ids)


@_safe("prune")
def _prune(conn) -> None:
    """刪掉 RETENTION_DAYS 之前的 etl_runs。每次 start_run 開頭呼叫一次，
    成本低（單純 DELETE WHERE started_at < cutoff）。
    """
    conn.execute(
        "DELETE FROM etl_runs WHERE started_at < datetime('now', ?)",
        (f"-{RETENTION_DAYS} days",),
    )


@_safe("start_run")
def start_run(job_name: str, source: Optional[str] = None) -> Optional[int]:
    """INSERT 一筆 status='running'，回傳 row id（給 finish_run 用）。

    source: 'twstock' / 'finmind' / 'yfinance' / 'mops' / 'twse_tpex' 等。
    """
    triggered_by = os.environ.get("ETL_TRIGGERED_BY", "unknown")
    args_str = " ".join(sys.argv[1:]) if len(sys.argv) > 1 else ""
    started = datetime.now().isoformat(timespec="seconds")

    conn = connect()
    try:
        _prune(conn)
        # 先把上次重開機/watchdog 留下的孤兒 running row 接回（標 interrupted），
        # 再插入本次 row（本次 pid 尚未寫入，不會被自己 reconcile 掉）。
        reconcile_orphans(conn)
        cur = conn.execute(
            """
            INSERT INTO etl_runs (job_name, source, triggered_by, started_at, status, pid, args)
            VALUES (?, ?, ?, ?, 'running', ?, ?)
            """,
            (job_name, source, triggered_by, started, os.getpid(), args_str or None),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


@_safe("auto_llm_usage")
def _auto_llm_usage() -> Optional[str]:
    """本次 process 有打過 LLM 的話，回 per-provider 成交次數的 JSON。

    刻意做成**自動抓**而不是要求每支 ETL 自己傳：新增一支 LLM ETL 的人不會知道
    有這回事，而漏傳不會報錯、只會靜靜少一筆監控資料 —— 本專案已經被這種
    「漏了也沒人發現」的形狀咬過三次（2026-08 的 status 寫死 success）。

    `api.llm` 沒被 import 過（純資料 ETL）→ `sys.modules` 查不到 → 回 None，
    不會為了記帳而把 openai SDK 拉進每一支 ETL。
    """
    mod = sys.modules.get("api.llm")
    return mod.usage_json() if mod is not None else None


@_safe("finish_run")
def finish_run(
    run_id: Optional[int],
    status: str,
    *,
    returncode: Optional[int] = None,
    rows_inserted: Optional[int] = None,
    codes_attempted: Optional[int] = None,
    codes_succeeded: Optional[int] = None,
    codes_skipped: Optional[int] = None,
    failed_codes: Optional[list[str]] = None,
    finmind_calls: Optional[int] = None,
    finmind_waits: Optional[float] = None,
    error_msg: Optional[str] = None,
    llm_usage: Optional[str] = None,
) -> None:
    """UPDATE 該筆 row 的最終狀態 + 統計。

    status: 'success' | 'error' | 'cancelled' | 'partial'
    codes_skipped: pre-scan 判定資料已最新而跳過 FinMind call 的代碼數
    finmind_waits: 該次 run 撞 cap 累計 sleep 的秒數（從 throttle.session_wait_sec()）
    llm_usage: per-provider 成交次數 JSON。**留空會自動從 `api.llm` 抓** —— 見
        `_auto_llm_usage()`，不要求每支 LLM ETL 自己記得傳。
    """
    if run_id is None:
        return
    if llm_usage is None:
        llm_usage = _auto_llm_usage()

    finished = datetime.now().isoformat(timespec="seconds")
    conn = connect()
    try:
        row = conn.execute(
            "SELECT started_at FROM etl_runs WHERE id = ?", (run_id,)
        ).fetchone()
        if not row:
            return
        started = datetime.fromisoformat(row[0])
        duration = int((datetime.fromisoformat(finished) - started).total_seconds())

        codes_failed = len(failed_codes) if failed_codes is not None else None
        failed_json = (
            json.dumps(failed_codes, ensure_ascii=False) if failed_codes else None
        )
        finmind_waits_int = int(finmind_waits) if finmind_waits is not None else None

        conn.execute(
            """
            UPDATE etl_runs SET
                finished_at = ?, duration_sec = ?, status = ?, returncode = ?,
                rows_inserted = ?, codes_attempted = ?, codes_succeeded = ?,
                codes_failed = ?, codes_skipped = ?, failed_codes = ?,
                finmind_calls = ?, finmind_waits = ?, error_msg = ?,
                llm_usage = ?
            WHERE id = ?
            """,
            (
                finished,
                duration,
                status,
                returncode,
                rows_inserted,
                codes_attempted,
                codes_succeeded,
                codes_failed,
                codes_skipped,
                failed_json,
                finmind_calls,
                finmind_waits_int,
                error_msg,
                llm_usage,
                run_id,
            ),
        )
        conn.commit()
    finally:
        conn.close()
