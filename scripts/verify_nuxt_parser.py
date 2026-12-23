#!/usr/bin/env python
"""回歸驗證：`etl/etf_adapters/nuxt.py` 的純 Python 解析結果 vs 瀏覽器求出的真值。

`yuanta.py` 沒有 API 可用，靠解析元大官網 server-render 的 `window.__NUXT__`（帶變數
替換的 minified IIFE）。那是**對方隨時可能改版**的介面，所以留這支對照工具：拿
playwright 真的把 JS 跑起來取 `window.__NUXT__`，跟解析器的輸出逐欄位比對。

元大改版 / 解析器改動 / 懷疑數字怪怪的時候跑這支。**只有驗證時需要 node + playwright，
ETL 本身純 Python 不依賴它們。**

用法:
    # 先在任一目錄裝好 playwright（一次就好）
    mkdir -p /tmp/pw && cd /tmp/pw && npm init -y && npm i playwright && npx playwright install chromium

    ETF_VERIFY_PW_DIR=/tmp/pw python scripts/verify_nuxt_parser.py
    ETF_VERIFY_PW_DIR=/tmp/pw python scripts/verify_nuxt_parser.py 0050 00990A
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests

from etl.etf_adapters.nuxt import js_object_to_python, parse_nuxt, pick

DEFAULT_CODES = ["0050", "0056", "00713", "00940", "00990A", "00631L"]
PAGE = "https://www.yuantaetfs.com/product/detail/{code}/ratio"

_JS = r"""
import { chromium } from 'playwright'
const codes = process.argv.slice(2)
const b = await chromium.launch()
const out = {}
for (const c of codes) {
  const p = await b.newPage()
  try {
    await p.goto(`https://www.yuantaetfs.com/product/detail/${c}/ratio`,
                 { waitUntil: 'domcontentloaded', timeout: 60000 })
    await p.waitForTimeout(3500)
    out[c] = await p.evaluate(() => {
      let fw = null
      ;(function find(o){ if(!o||typeof o!=='object') return
        if (o.StockWeights) { fw = o; return }
        for (const k in o) find(o[k]) })(window.__NUXT__)
      return { summary: fw?.Summary ?? null, stocks: fw?.StockWeights ?? null }
    })
  } catch (e) { out[c] = null }
  await p.close()
}
console.log(JSON.stringify(out))
await b.close()
"""


def browser_truth(codes: list[str]) -> dict:
    """在有安裝 playwright 的目錄下跑 node，取回瀏覽器求值的真值。"""
    pw_dir = os.environ.get("ETF_VERIFY_PW_DIR")
    if not pw_dir or not (Path(pw_dir) / "node_modules" / "playwright").exists():
        raise SystemExit(
            "找不到 playwright。請先：\n"
            "  mkdir -p /tmp/pw && cd /tmp/pw && npm init -y && npm i playwright\n"
            "  npx playwright install chromium\n"
            "然後用 ETF_VERIFY_PW_DIR=/tmp/pw 再跑一次。\n"
            "（這只是驗證用；ETL 本身不需要 node/playwright。）"
        )
    js = Path(pw_dir) / "_verify_nuxt.mjs"
    js.write_text(_JS)
    try:
        r = subprocess.run(["node", str(js), *codes], capture_output=True, text=True, cwd=pw_dir)
        if r.returncode != 0:
            raise SystemExit(f"playwright 執行失敗:\n{r.stderr[-800:]}")
        return json.loads(r.stdout.strip().splitlines()[-1])
    finally:
        js.unlink(missing_ok=True)


def parsed(code: str) -> tuple[list, dict]:
    html = requests.get(PAGE.format(code=code), headers={"User-Agent": "Mozilla/5.0"}, timeout=30).text
    p = parse_nuxt(html)
    sw = js_object_to_python(pick(p["body"], "StockWeights"), p["varmap"]) or []
    raw_sum = pick(p["body"], "Summary")
    su = js_object_to_python(raw_sum, p["varmap"]) if raw_sum else {}
    return sw, su


def main() -> int:
    codes = sys.argv[1:] or DEFAULT_CODES
    print(f"驗證 {len(codes)} 檔：{', '.join(codes)}\n")
    truth = browser_truth(codes)

    all_ok = True
    for code in codes:
        t = truth.get(code)
        if not t or t.get("stocks") is None:
            print(f"{code:8} ⚠️  瀏覽器取不到真值（頁面改版或載入失敗）")
            all_ok = False
            continue
        mine, my_sum = parsed(code)
        exp = t["stocks"]
        diffs = []
        if len(mine) != len(exp):
            diffs.append(f"筆數 {len(mine)} vs {len(exp)}")
        for a, b in zip(mine, exp):
            for k in ("code", "name", "weights", "qty"):
                if a.get(k) != b.get(k):
                    diffs.append(f"{a.get('code')}.{k}: {a.get(k)!r} vs {b.get(k)!r}")
        if (my_sum or {}).get("fundsize") != (t.get("summary") or {}).get("fundsize"):
            diffs.append(f"fundsize {my_sum.get('fundsize')} vs {(t.get('summary') or {}).get('fundsize')}")

        if diffs:
            all_ok = False
            print(f"{code:8} ❌ {len(mine)} 筆，{len(diffs)} 處差異")
            for d in diffs[:5]:
                print(f"           {d}")
        else:
            print(f"{code:8} ✅ {len(mine)} 筆逐欄位一致")

    print()
    if all_ok:
        print("✅ 解析器與瀏覽器完全一致")
        return 0
    print("❌ 有落差 —— 元大可能改版，檢查 etl/etf_adapters/nuxt.py")
    return 1


if __name__ == "__main__":
    sys.exit(main())
