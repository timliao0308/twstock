"""市場級（一天一次全市場）行情/籌碼/估值來源 —— TWSE + TPEx 官方免費端點。

**存在理由（2026-09）**：`update_chips` / `update_valuation` /
`update_foreign_shareholding` 三支都是「逐檔 × 一次 FinMind call」，scope ~660 檔
就是每天約 1,965 次呼叫。FinMind 免費額度是**綁 IP、全域約 600/hr**（見 開發筆記
「FinMind 額度是綁 IP 不是綁帳號」），於是這三支有 **90%+ 的時間是躺在限流器裡睡覺**：

| ETL | 2026-09-03/04 實測 duration | 其中 finmind_waits |
|---|---|---|
| `foreign_shareholding` | 6,781 s | **6,464 s（95%）** |
| `valuation` | 7,037 s | **6,611 s（94%）** |
| `chips` | 3,457 s | **3,179 s（92%）** |

晚班因此拖到隔天 01:30 才收工，還連帶把公告 ETL 推出 snapshot 視窗（另一個事故）。
FinMind 的「不帶 data_id 抓全市場」是**付費**功能（實測回 400 `Your level is
register`），所以省不了呼叫次數 —— 只能換來源。

TWSE / TPEx 官方都有「一天一個檔案、涵蓋全市場」的免費端點，跟本專案既有的
`update_futures`（TAIFEX CSV）、`init/market_cap_snapshot`（TWSE/TPEx 收盤）同一個路數。
**三個資料集 × 兩個市場 = 每天約 6 個 HTTP 請求，取代約 1,965 次 FinMind call。**

**上線前對帳結果（2026-09-04，跟 FinMind 已寫進 DB 的值逐檔比對）**：
  chips     交集 504 檔 → 不符 **0**
  foreign   交集 506 檔 → 不符 **0**
  valuation 交集 504 檔 → 不符 44，且**全部是同一個形狀**：虧損股的本益比
            TWSE 給 `-`（→ None），FinMind 存 `0.0`。**TWSE 這邊才是對的** ——
            FinMind 的 0 正是 開發筆記 記載過的坑（`_score_growth_valuation`
            得特地加 `per_now > 0` guard，否則 `0 <= ceiling` 恆真、虧損股白拿 +30 分）。
            PBR / 殖利率完全一致。

**覆蓋範圍（哪些有「指定日期」的能力）**：

| 資料集 | TWSE | TPEx |
|---|---|---|
| 三大法人 | `fund/T86` ✅ 可指定日期 | `insti/dailyTrade` ✅ 可指定日期 |
| 外資持股 | `fund/MI_QFIIS` ✅ 可指定日期 | `insti/qfii` ✅ 可指定日期 |
| PER/PBR/殖利率 | `afterTrading/BWIBBU_d` ✅ 可指定日期 | ⚠️ 只有 OpenAPI，**僅最新一日** |

TPEx 的 PER 只有 OpenAPI（`tpex_mainboard_peratio_analysis`，不吃日期參數），
所以「補非最新交易日的上櫃估值」這一格 bulk 補不到 —— 那些（scope 內約 154 檔）
仍由 FinMind 逐檔補。**這正是為什麼呼叫端必須是「bulk 先跑、剩下的交給 FinMind」
而不是「bulk 取代 FinMind」**：bulk 是快速路徑，FinMind 是永遠在的安全網。

任何一支端點掛掉都只回空 dict + 印警告，呼叫端自然退回 FinMind，不會讓 ETL 失敗。
"""
from __future__ import annotations

import sys
from datetime import date

import requests

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
}
_TIMEOUT = 30

TWSE_T86 = "https://www.twse.com.tw/rwd/zh/fund/T86"
TWSE_BWIBBU = "https://www.twse.com.tw/rwd/zh/afterTrading/BWIBBU_d"
TWSE_QFIIS = "https://www.twse.com.tw/rwd/zh/fund/MI_QFIIS"
TPEX_INSTI = "https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade"
TPEX_QFII = "https://www.tpex.org.tw/www/zh-tw/insti/qfii"
TPEX_PER_OPENAPI = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis"


def _get_json(url: str, params: dict, label: str):
    try:
        r = requests.get(url, params=params, headers=_HEADERS, timeout=_TIMEOUT)
        r.raise_for_status()
        if "json" not in (r.headers.get("content-type") or ""):
            print(f"  [bulk] {label}: 非 JSON 回應（端點可能改版）", file=sys.stderr)
            return None
        return r.json()
    except Exception as e:  # noqa: BLE001
        print(f"  [bulk] {label} failed: {e}", file=sys.stderr)
        return None


def _num(v) -> float | None:
    """'1,234' / '12.15%' / '-' / 13.28 → float | None。"""
    if isinstance(v, (int, float)):
        return float(v)
    if not isinstance(v, str):
        return None
    s = v.replace(",", "").replace("%", "").strip()
    if not s or s in {"-", "--", "N/A"}:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _lots(shares: float | None) -> int:
    """股 → 張（1 張 = 1000 股）。跟 update_chips._to_lots 同慣例。"""
    return 0 if shares is None else int(round(shares / 1000))


def _twse_date(d: date) -> str:
    return d.strftime("%Y%m%d")


def _tpex_date(d: date) -> str:
    return d.strftime("%Y/%m/%d")


def _twse_rows(js) -> tuple[dict[str, int], list]:
    """TWSE RWD 回應 → (field→index, data rows)。"""
    fields = js.get("fields") or []
    return {f: i for i, f in enumerate(fields)}, (js.get("data") or [])


# ====== 三大法人（張，跟 institutional_daily 同單位）======

def chips_by_date(d: date) -> dict[str, tuple[int, int, int]]:
    """回 {code: (foreign_net, trust_net, dealer_net)}，單位張。空 dict = 抓不到。

    分類口徑刻意跟 `update_chips._classify` 對齊：
      foreign = 外陸資(不含外資自營商) + 外資自營商
      dealer  = 自營商(自行買賣) + 自營商(避險)
    """
    out: dict[str, tuple[int, int, int]] = {}

    js = _get_json(TWSE_T86, {"date": _twse_date(d), "selectType": "ALL",
                              "response": "json"}, "TWSE T86")
    if js and js.get("stat") == "OK":
        idx, rows = _twse_rows(js)
        need = ["外陸資買賣超股數(不含外資自營商)", "外資自營商買賣超股數", "投信買賣超股數",
                "自營商買賣超股數(自行買賣)", "自營商買賣超股數(避險)"]
        if all(k in idx for k in need):
            for r in rows:
                code = (r[0] or "").strip()
                if not code:
                    continue
                foreign = (_num(r[idx[need[0]]]) or 0) + (_num(r[idx[need[1]]]) or 0)
                dealer = (_num(r[idx[need[3]]]) or 0) + (_num(r[idx[need[4]]]) or 0)
                out[code] = (_lots(foreign), _lots(_num(r[idx[need[2]]])), _lots(dealer))
        else:
            print("  [bulk] TWSE T86 欄位改版，略過", file=sys.stderr)

    js = _get_json(TPEX_INSTI, {"type": "Daily", "sect": "EW", "date": _tpex_date(d),
                                "id": "", "response": "json"}, "TPEx dailyTrade")
    tables = (js or {}).get("tables") or []
    rows = tables[0].get("data") if tables else None
    if rows:
        # 24 欄 = 代號(0) + 名稱(1) + 7 組(買進/賣出/買賣超) + 三大法人合計(23)。
        # 組序：外資不含自營商(2-4) / 外資自營商(5-7) / 外資合計(8-10) / 投信(11-13) /
        #       自營自行(14-16) / 自營避險(17-19) / 自營合計(20-22)
        # → 取「合計」欄位，語意與 TWSE 側相同。
        # ⚠️ 代號在 index 0 —— 跟同站的 insti/qfii 不一樣（那支第一欄是「排行」、
        #    代號在 index 1）。兩支長得像但欄序不同，別互相套用。
        for r in rows:
            if len(r) < 24:
                continue
            code = (r[0] or "").strip()
            if not code:
                continue
            out[code] = (_lots(_num(r[10])), _lots(_num(r[13])), _lots(_num(r[22])))
    return out


# ====== PER / PBR / 殖利率 ======

def valuation_by_date(d: date, *, tpex_is_latest: bool = False) -> dict[str, tuple]:
    """回 {code: (per, pbr, dividend_yield)}，任一欄可能是 None（虧損股 PER 即為 None）。

    `tpex_is_latest` 為 True 才會去打 TPEx OpenAPI —— 那支不吃日期參數、永遠回最新
    交易日，對非最新日呼叫會**寫進錯誤日期**。呼叫端要自己確認 d 就是最新交易日。
    """
    out: dict[str, tuple] = {}

    js = _get_json(TWSE_BWIBBU, {"date": _twse_date(d), "selectType": "ALL",
                                 "response": "json"}, "TWSE BWIBBU")
    if js and js.get("stat") == "OK":
        idx, rows = _twse_rows(js)
        need = ["本益比", "股價淨值比", "殖利率(%)"]
        if all(k in idx for k in need):
            for r in rows:
                code = (r[0] or "").strip()
                if code:
                    out[code] = tuple(_num(r[idx[k]]) for k in need)
        else:
            print("  [bulk] TWSE BWIBBU 欄位改版，略過", file=sys.stderr)

    if tpex_is_latest:
        js = _get_json(TPEX_PER_OPENAPI, {}, "TPEx peratio openapi")
        if isinstance(js, list):
            roc = f"{d.year - 1911}{d.month:02d}{d.day:02d}"
            for r in js:
                # 這支不吃日期參數 —— 自己核對它回的 Date，對不上就整批不要，
                # 否則會把別天的估值寫成今天的（比缺資料更糟）。
                if str(r.get("Date") or "") != roc:
                    print(f"  [bulk] TPEx peratio 回的是 {r.get('Date')} ≠ {roc}，整批略過",
                          file=sys.stderr)
                    break
                code = (r.get("SecuritiesCompanyCode") or "").strip()
                if code:
                    out[code] = (_num(r.get("PriceEarningRatio")),
                                 _num(r.get("PriceBookRatio")),
                                 _num(r.get("YieldRatio")))
    return out


# ====== 外資持股比率 ======

def foreign_by_date(d: date) -> dict[str, tuple]:
    """回 {code: (foreign_ratio, foreign_shares, upper_limit_ratio, shares_issued)}。"""
    out: dict[str, tuple] = {}

    js = _get_json(TWSE_QFIIS, {"date": _twse_date(d), "selectType": "ALLBUT0999",
                                "response": "json"}, "TWSE QFIIS")
    if js and js.get("stat") == "OK":
        idx, rows = _twse_rows(js)
        need = ["全體外資及陸資持股比率", "全體外資及陸資持有股數",
                "外資及陸資共用法令投資上限比率", "發行股數"]
        if all(k in idx for k in need):
            for r in rows:
                code = (r[0] or "").strip()
                if not code:
                    continue
                shares = _num(r[idx[need[1]]])
                issued = _num(r[idx[need[3]]])
                out[code] = (
                    _num(r[idx[need[0]]]),
                    int(shares) if shares is not None else None,
                    _num(r[idx[need[2]]]),
                    int(issued) if issued is not None else None,
                )
        else:
            print("  [bulk] TWSE QFIIS 欄位改版，略過", file=sys.stderr)

    js = _get_json(TPEX_QFII, {"date": _tpex_date(d), "response": "json"}, "TPEx qfii")
    tables = (js or {}).get("tables") or []
    rows = tables[0].get("data") if tables else None
    if rows:
        # 欄序：排行 代號 名稱 發行股數(A) 尚可投資股數(B) 持有股數(C) 尚可投資比率(D) 持股比率(E) 上限(F) 備註
        for r in rows:
            if len(r) < 9:
                continue
            code = (r[1] or "").strip()
            if not code:
                continue
            shares = _num(r[5])
            issued = _num(r[3])
            out[code] = (
                _num(r[7]),
                int(shares) if shares is not None else None,
                _num(r[8]),
                int(issued) if issued is not None else None,
            )
    return out


# ====== 呼叫端共用的 prefill 迴圈 ======

# 只用 bulk 補最近 N 個交易日。更舊的缺口（新股回溯 7 個月、久未跑的機器）留給
# FinMind 逐檔抓 —— 那種情境本來就少，而 bulk 是「一天一個請求」，拿它補半年
# 等於 120 個請求打官方站，不划算也不禮貌。
BULK_MAX_DAYS = 15


def prefill(
    conn,
    *,
    work: list[tuple[str, str]],
    target_date: str,
    valid_days: set | None,
    fetch,
    write,
    label: str,
) -> tuple[int, int]:
    """對 work 涵蓋的交易日逐日抓全市場、寫進 DB。回 (寫入列數, 實際抓的日數)。

    work    : [(code, start_date_str), ...]，即各 ETL pre-scan 算出的待補清單
    fetch   : (date, is_latest) -> {code: payload}
    write   : (conn, date_str, [(code, payload), ...]) -> 寫入列數
    valid_days: `etl_calendar.trading_days(conn)`；None 代表不過濾

    只補 work 裡實際出現的代碼，不會擴大 scope。任何一天抓不到就跳過那天，
    剩下的自然留給呼叫端的 FinMind 迴圈 —— bulk 永遠只是快速路徑。
    """
    if not work:
        return 0, 0
    wanted = {c for c, _ in work}
    earliest = min(s for _, s in work)
    days = sorted(d for d in (valid_days or set())
                  if earliest <= d <= target_date) if valid_days else []
    if not days:
        # 沒有 trading_days 可用時退成「只補 target 當天」，不臆測中間有哪些交易日
        days = [target_date]
    days = days[-BULK_MAX_DAYS:]

    total = 0
    fetched = 0
    for ds in days:
        d = date.fromisoformat(ds)
        payload = fetch(d, ds == target_date)
        if not payload:
            continue
        fetched += 1
        items = [(c, v) for c, v in payload.items() if c in wanted]
        if items:
            total += write(conn, ds, items)
    print(f"  [bulk] {label}: {fetched}/{len(days)} 天抓到資料，寫入 {total} 列"
          f"（省下的 FinMind 呼叫由 pre-scan 重算後反映）")
    return total, fetched
