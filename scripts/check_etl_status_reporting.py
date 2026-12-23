#!/usr/bin/env python3
"""靜態檢查：ETL 收尾不得用寫死的 "success" 蓋住失敗計數。

**為什麼需要這支**：這個 bug 在 2026-08 一個月內出現三次，而且每次都是靜默的
——ETL 天天回報 success，`/etl-monitor` 全綠，資料卻在缺：

  * `update_prices`   TWSE 速率封鎖，679 檔只成功 240，**十天沒人發現**
  * `update_news`     `status="success" if not errors else "success"`
                      （兩個分支都是 success），LLM 全滅三個月
  * `analyze_announcements`  同樣無條件 success

共同形狀：函式裡有 `failed_codes` / `errors` 這類計數器，`finish_run` 卻寫死
`"success"`。人工 code review 抓不到，因為每一支單獨看都很合理。

用法（CI / pre-commit / 手動）：
    python scripts/check_etl_status_reporting.py
退出碼 1 = 有問題。新增 ETL 時請一併跑過。
"""
from __future__ import annotations

import ast
import pathlib
import re
import sys

# 視為「失敗計數器」的變數名。刻意用子字串比對，寧可多報也不要漏。
FAIL_HINTS = ("failed", "errors", "error_n", "err_count")

# 誤判豁免：`bytes.decode(errors="replace")` 這種與失敗無關的 `errors`
FALSE_POSITIVE = re.compile(r'errors\s*=\s*["\']')

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _status_arg(call: ast.Call) -> ast.expr | None:
    """finish_run 的 status：第 2 個位置參數，或 status= 關鍵字。"""
    status = call.args[1] if len(call.args) >= 2 else None
    for kw in call.keywords:
        if kw.arg == "status":
            status = kw.value
    return status


def _names_in(node: ast.expr) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def check_file(path: pathlib.Path) -> list[str]:
    src = path.read_text()
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return [f"{path}: 無法解析（{e}）"]

    problems: list[str] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        # 這個 function 裡真的存在的失敗計數器（排除 decode(errors=...) 誤判）
        counters: set[str] = set()
        for node in ast.walk(fn):
            if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store,)):
                if any(h in node.id for h in FAIL_HINTS):
                    counters.add(node.id)
        counters = {c for c in counters if not FALSE_POSITIVE.search(f"{c}=")}
        if not counters:
            continue

        for node in ast.walk(fn):
            if not isinstance(node, ast.Call):
                continue
            if getattr(node.func, "attr", getattr(node.func, "id", "")) != "finish_run":
                continue
            status = _status_arg(node)
            if not (isinstance(status, ast.Constant) and status.value == "success"):
                continue
            # 這次呼叫有沒有把失敗計數器傳進去？傳了就代表作者知道有失敗、
            # 卻仍宣告 success —— 正是要抓的形狀。
            passed: set[str] = set()
            for kw in node.keywords:
                passed |= _names_in(kw.value)
            leaked = counters & passed
            if leaked:
                problems.append(
                    f"{path.relative_to(ROOT)}:{node.lineno} "
                    f"finish_run 寫死 \"success\"，但同一次呼叫就帶著失敗計數 "
                    f"{sorted(leaked)} → 應改成 "
                    f"`\"success\" if not {sorted(leaked)[0]} else \"partial\"`"
                )
    return problems


def main() -> int:
    problems: list[str] = []
    for path in sorted((ROOT / "etl").rglob("*.py")):
        problems += check_file(path)

    if problems:
        print("✗ ETL 收尾把失敗蓋成 success：\n")
        for p in problems:
            print(f"  {p}")
        print(
            "\n有失敗就要回報 partial，否則 /etl-monitor 全綠、資料靜默缺失。"
            "\n（2026-08 已因此發生三次事故，見本檔 docstring）"
        )
        return 1

    print("✓ ETL 收尾狀態回報檢查通過")
    return 0


if __name__ == "__main__":
    sys.exit(main())
