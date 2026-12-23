"""解析 Nuxt SSR payload（`window.__NUXT__`）的小工具。

元大 ETF 官網把持股資料 server-render 進 HTML 的 `window.__NUXT__`，形式是一個
**帶變數替換的 minified IIFE**：

    window.__NUXT__=(function(a,b,c,…,755 個參數){return {…, weights:iv, …}}(null,false,1,2,…))

也就是說物件裡的值可能是識別字（`iv`）而不是字面值，必須先把「參數名 → 實際引數」
的對照表建起來才還原得出來。

為什麼不用瀏覽器 / node 去 eval：這支 ETL 掛在 launchd 每天跑，多綁一個 headless
瀏覽器或 node runtime 只為了讀一個物件，維運成本和失敗面都不划算。這裡改成
純 Python 解析，並用 `scripts/verify_nuxt_parser.py` 拿瀏覽器求出的真值回歸驗證。

只實作「夠用」的子集：JS 字面值 tokenizer（null/true/false/數字/字串）+ 物件/陣列的
括號配對擷取 + 識別字替換。不是通用 JS parser，也不需要是。
"""
from __future__ import annotations

import json
import re
from typing import Any, Optional

_IIFE_RE = re.compile(r"window\.__NUXT__\s*=\s*\(function\(([^)]*)\)")


def _parse_js_literal_list(s: str, start: int) -> tuple[list[Any], int]:
    """從 s[start] （'(' 的下一個字元）開始讀 JS 字面值逗號列表，直到對應的 ')'。

    回傳 (值列表, 結束括號的 index)。只支援 null / true / false / 數字 / 字串
    （單雙引號皆可、含跳脫）—— Nuxt 的引數列實際上就只有這些。
    """
    vals: list[Any] = []
    i = start
    n = len(s)
    buf_start = i
    depth = 0

    def flush(tok: str) -> None:
        tok = tok.strip()
        if tok == "":
            return
        if tok == "null":
            vals.append(None)
        elif tok == "true":
            vals.append(True)
        elif tok == "false":
            vals.append(False)
        elif tok == "void 0" or tok == "undefined":
            vals.append(None)
        else:
            try:
                vals.append(int(tok))
            except ValueError:
                try:
                    vals.append(float(tok))
                except ValueError:
                    vals.append(tok)  # 少見形式：原樣保留，不讓整批解析失敗

    while i < n:
        c = s[i]
        if c in "\"'":
            quote = c
            j = i + 1
            out = []
            while j < n:
                if s[j] == "\\":
                    nxt = s[j + 1]
                    out.append({"n": "\n", "t": "\t", "r": "\r", "\\": "\\",
                                '"': '"', "'": "'", "/": "/"}.get(nxt, "\\" + nxt))
                    j += 2
                    continue
                if s[j] == quote:
                    break
                out.append(s[j])
                j += 1
            vals.append("".join(out))
            i = j + 1
            # 跳到下一個逗號
            while i < n and s[i] not in ",)":
                i += 1
            if i < n and s[i] == ",":
                i += 1
            buf_start = i
            continue
        if c in "[{(":
            depth += 1
        elif c in "]}":
            depth -= 1
        elif c == ")" and depth == 0:
            flush(s[buf_start:i])
            return vals, i
        elif c == ")":
            depth -= 1
        elif c == "," and depth == 0:
            flush(s[buf_start:i])
            buf_start = i + 1
        i += 1
    raise ValueError("找不到 IIFE 引數列的結尾 ')'")


def _extract_balanced(s: str, start: int) -> str:
    """從 s[start]（'[' 或 '{'）擷取到配對的閉括號（字串內的括號不計）。"""
    open_c = s[start]
    close_c = {"[": "]", "{": "}"}[open_c]
    depth = 0
    i = start
    n = len(s)
    while i < n:
        c = s[i]
        if c in "\"'":
            q = c
            i += 1
            while i < n and s[i] != q:
                if s[i] == "\\":
                    i += 1
                i += 1
        elif c == open_c:
            depth += 1
        elif c == close_c:
            depth -= 1
            if depth == 0:
                return s[start:i + 1]
        i += 1
    raise ValueError("括號不配對")


_IDENT_RE = re.compile(r"(?<![\w$.\"'])([A-Za-z_$][\w$]*)(?![\w$\"']*\s*:)")
_KEY_RE = re.compile(r"([{,])\s*([A-Za-z_$][\w$]*)\s*:")


def js_object_to_python(src: str, varmap: dict[str, Any]) -> Any:
    """把 minified JS 物件/陣列字面值（可能含識別字）轉成 Python 物件。

    步驟：unquoted key 補引號 → 識別字換成它的實際值 → json.loads。
    """
    # 1. key 補引號： {code:"AMD"} → {"code":"AMD"}
    out = _KEY_RE.sub(lambda m: f'{m.group(1)}"{m.group(2)}":', src)
    if out and out[0] == "{":
        out = re.sub(r"^\{\s*([A-Za-z_$][\w$]*)\s*:", lambda m: '{"' + m.group(1) + '":', out)

    # 2. JS 允許省略前導 0 的小數（`weights:.98`），JSON 不允許 → 補 0
    out = re.sub(r"([:,\[])\s*(-?)\.(\d)", lambda m: f"{m.group(1)}{m.group(2)}0.{m.group(3)}", out)

    # 3. 值位置的識別字 → 實際值
    def repl(m: re.Match) -> str:
        name = m.group(1)
        if name in ("true", "false", "null"):
            return name
        if name in varmap:
            return json.dumps(varmap[name], ensure_ascii=False)
        return "null"  # 不認得的識別字寧可給 null 也不要讓整批爆掉

    parts: list[str] = []
    i = 0
    n = len(out)
    while i < n:  # 跳過字串內容不做替換
        c = out[i]
        if c == '"':
            j = i + 1
            while j < n and out[j] != '"':
                if out[j] == "\\":
                    j += 1
                j += 1
            parts.append(out[i:j + 1])
            i = j + 1
        else:
            j = i
            while j < n and out[j] != '"':
                j += 1
            parts.append(_IDENT_RE.sub(repl, out[i:j]))
            i = j
    return json.loads("".join(parts))


def parse_nuxt(html: str) -> dict[str, Any]:
    """回傳 {'varmap': {...}, 'raw': IIFE 內容字串}，供 caller 取需要的片段。"""
    m = _IIFE_RE.search(html)
    if not m:
        raise ValueError("找不到 window.__NUXT__ IIFE")
    params = [p.strip() for p in m.group(1).split(",") if p.strip()]

    body_start = html.index("{", m.end())
    # IIFE 尾巴：從 body 之後找 '}(' 的引數列
    depth = 0
    i = body_start
    n = len(html)
    while i < n:
        c = html[i]
        if c in "\"'":
            q = c
            i += 1
            while i < n and html[i] != q:
                if html[i] == "\\":
                    i += 1
                i += 1
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                break
        i += 1
    body = html[body_start:i + 1]
    args_open = html.index("(", i)
    args, _ = _parse_js_literal_list(html, args_open + 1)

    varmap = dict(zip(params, args))
    return {"varmap": varmap, "body": body}


def pick(body: str, key: str) -> Optional[str]:
    """從 body 取出 `key:` 後面那個物件/陣列的原始字串。"""
    m = re.search(rf"(?<![\w$]){re.escape(key)}\s*:\s*([\[{{])", body)
    if not m:
        return None
    return _extract_balanced(body, m.end(1) - 1)
