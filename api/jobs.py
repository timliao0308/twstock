from __future__ import annotations

import os
import subprocess
import sys
import threading
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Deque

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class JobState:
    name: str
    status: str = "idle"  # idle | running | success | error
    started_at: str | None = None
    finished_at: str | None = None
    returncode: int | None = None
    log: Deque[str] = field(default_factory=lambda: deque(maxlen=400))


class JobRunner:
    def __init__(self) -> None:
        self._jobs: dict[str, JobState] = {}
        self._locks: dict[str, threading.Lock] = {}

    def state(self, name: str) -> JobState:
        return self._jobs.setdefault(name, JobState(name=name))

    def all_states(self) -> dict[str, dict]:
        return {
            name: {
                "name": s.name,
                "status": s.status,
                "started_at": s.started_at,
                "finished_at": s.finished_at,
                "returncode": s.returncode,
                "log": list(s.log),
            }
            for name, s in self._jobs.items()
        }

    def start(self, name: str, args: list[str]) -> tuple[bool, str]:
        lock = self._locks.setdefault(name, threading.Lock())
        if not lock.acquire(blocking=False):
            return False, "already running"
        state = self.state(name)
        state.status = "running"
        state.started_at = datetime.now().isoformat(timespec="seconds")
        state.finished_at = None
        state.returncode = None
        state.log.clear()
        state.log.append(f"$ {' '.join(args)}")

        def _run() -> None:
            try:
                # 給 etl/run_log 知道是 UI 觸發的
                env = {**os.environ, "ETL_TRIGGERED_BY": "manual"}
                proc = subprocess.Popen(
                    args,
                    cwd=str(PROJECT_ROOT),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    env=env,
                )
                assert proc.stdout is not None
                for line in proc.stdout:
                    state.log.append(line.rstrip())
                proc.wait()
                state.returncode = proc.returncode
                state.status = "success" if proc.returncode == 0 else "error"
            except Exception as e:
                state.log.append(f"FATAL: {e}")
                state.status = "error"
            finally:
                state.finished_at = datetime.now().isoformat(timespec="seconds")
                lock.release()

        threading.Thread(target=_run, daemon=True).start()
        return True, "started"


runner = JobRunner()


def run_prices(backfill: bool = False, codes: list[str] | None = None) -> tuple[bool, str]:
    args = [sys.executable, "-m", "etl.update_prices"]
    if backfill:
        args.append("--backfill")
    if codes:
        args.extend(["--codes", ",".join(codes)])
    return runner.start("prices", args)


def run_fundamentals(codes: list[str] | None = None) -> tuple[bool, str]:
    args = [sys.executable, "-m", "etl.update_fundamentals"]
    if codes:
        args.extend(["--codes", ",".join(codes)])
    return runner.start("fundamentals", args)


def run_chips(codes: list[str] | None = None) -> tuple[bool, str]:
    args = [sys.executable, "-m", "etl.update_chips"]
    if codes:
        args.extend(["--codes", ",".join(codes)])
    return runner.start("chips", args)


def run_valuation(codes: list[str] | None = None) -> tuple[bool, str]:
    args = [sys.executable, "-m", "etl.update_valuation"]
    if codes:
        args.extend(["--codes", ",".join(codes)])
    return runner.start("valuation", args)


def run_macro() -> tuple[bool, str]:
    return runner.start("macro", [sys.executable, "-m", "etl.update_macro"])
