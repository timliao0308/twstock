"""大盤 regime 訊號 vs 後續 TAIEX 報酬 實證分析（read-only）。

姊妹腳本 `analyze_futures_signals.py` 驗的是期貨面（basis / OI z-score）；這支驗的是
2026-08 新加的兩個維度：

  寬度 (market_breadth_daily，2024-04 起)
    pct_advancing / pct_above_ma20 / pct_above_ma60 / pct_net_new_high
  信用 (margin_daily，2015-01 起)
    融資餘額 5 日變化 % / 20 日 z-score / 「指數跌+融資暴減」去槓桿事件

外加指數自身的 dev60（距 60 日均線乖離）當對照組 —— 如果寬度打不贏一條均線乖離，
就沒有理由多養一張表。

所有 forward 報酬都從 t+1 起算（收盤後才知道訊號值），無 lookahead。

用法: python analyze_market_regime.py
"""
from __future__ import annotations

import sqlite3


import pandas as pd

con = sqlite3.connect("data/stocks.db")

twii = pd.read_sql("SELECT date, value close FROM macro_daily WHERE series='TWII' ORDER BY date", con)
breadth = pd.read_sql("SELECT * FROM market_breadth_daily ORDER BY date", con)
margin = pd.read_sql("SELECT date, margin_balance, short_balance FROM margin_daily ORDER BY date", con)
con.close()

for d in (twii, breadth, margin):
    d["date"] = pd.to_datetime(d["date"])

t = twii.set_index("date").sort_index()
t["ret"] = t["close"].pct_change()
for h in (1, 3, 5, 10, 20):
    t[f"fwd{h}"] = t["ret"].iloc[::-1].rolling(h).sum().iloc[::-1].shift(-1) * 100

t["ma60"] = t["close"].rolling(60).mean()
t["dev60"] = (t["close"] / t["ma60"] - 1) * 100
t["ret5"] = t["close"].pct_change(5) * 100
t["uptrend"] = t["close"] > t["ma60"]

df = t.join(breadth.set_index("date"), how="left").join(margin.set_index("date"), how="left")

# --- 信用面衍生訊號 ---
df["mgn_chg1"] = df["margin_balance"].pct_change() * 100
df["mgn_chg5"] = df["margin_balance"].pct_change(5) * 100
df["mgn_z20"] = (df["mgn_chg1"] - df["mgn_chg1"].rolling(20).mean()) / df["mgn_chg1"].rolling(20).std()

BASE_COLS = [f"fwd{h}" for h in (1, 5, 10, 20)]


def _fmt(v) -> str:
    return "  n/a " if pd.isna(v) else f"{v:+6.2f}"


def corr_table(title: str, sigs: list[tuple[str, str]], sub: pd.DataFrame) -> None:
    print(f"\n=== {title} — 相關係數（|r|<0.1 ≈ 無預測力）===")
    print(f"{'signal':26} {'n':>5}  " + "  ".join(f"fwd{h:>2}d" for h in (1, 5, 10, 20)))
    for label, col in sigs:
        d = sub.dropna(subset=[col] + BASE_COLS)
        if len(d) < 30:
            print(f"{label:26} {len(d):>5}  (樣本不足)")
            continue
        rs = "  ".join(f"{d[col].corr(d[f'fwd{h}']):+6.3f}" for h in (1, 5, 10, 20))
        print(f"{label:26} {len(d):>5}  {rs}")


def bucket_table(title: str, col: str, edges: list[float], labels: list[str], sub: pd.DataFrame) -> None:
    d = sub.dropna(subset=[col]).copy()
    if len(d) < 30:
        print(f"\n[{title}] 樣本不足 (n={len(d)})")
        return
    d["b"] = pd.cut(d[col], edges, labels=labels)
    g = d.groupby("b", observed=True).agg(n=("close", "size"), **{c: (c, "mean") for c in BASE_COLS})
    print(f"\n=== {title} — 分桶後續平均報酬 % ===")
    print(f"{'bucket':16} {'n':>5}  " + "  ".join(f"fwd{h:>2}d" for h in (1, 5, 10, 20)))
    for b, r in g.iterrows():
        print(f"{str(b):16} {int(r.n):>5}  " + "  ".join(_fmt(r[c]) for c in BASE_COLS))


def baseline(sub: pd.DataFrame, label: str) -> None:
    d = sub.dropna(subset=BASE_COLS)
    print(f"{'[基準] ' + label:16} {len(d):>5}  " + "  ".join(_fmt(d[c].mean()) for c in BASE_COLS))


print("=" * 78)
print("資料涵蓋")
print("=" * 78)
for name, d in (("TWII", t), ("breadth", breadth.set_index("date")), ("margin", margin.set_index("date"))):
    print(f"  {name:9} {len(d):>5} 天  {d.index.min().date()} ~ {d.index.max().date()}")

# =============================================================================
# 1. 寬度（樣本 2024-04 起，含 2024-08 日圓套利崩盤 + 2025-04 關稅崩盤）
# =============================================================================
bw = df.dropna(subset=["pct_above_ma20"])
print("\n" + "=" * 78)
print(f"1. 市場寬度   樣本 {len(bw)} 天  {bw.index.min().date()} ~ {bw.index.max().date()}")
print("=" * 78)
corr_table("寬度訊號", [
    ("騰落 pct_advancing", "pct_advancing"),
    ("站上MA20 %", "pct_above_ma20"),
    ("站上MA60 %", "pct_above_ma60"),
    ("淨新高 %", "pct_net_new_high"),
    ("[對照] 指數dev60", "dev60"),
], bw)

print()
baseline(bw, "全期")
bucket_table("站上MA20 %", "pct_above_ma20", [-1, 20, 35, 50, 65, 101],
             ["<20 洗盤", "20-35", "35-50", "50-65", ">65 過熱"], bw)
bucket_table("淨新高 %", "pct_net_new_high", [-100, -8, -3, 0, 3, 8, 100],
             ["<-8", "-8~-3", "-3~0", "0~3", "3~8", ">8"], bw)
bucket_table("[對照] 指數dev60", "dev60", [-100, -8, -4, 0, 4, 8, 100],
             ["<-8%", "-8~-4", "-4~0", "0~4", "4~8", ">8%"], bw)

# =============================================================================
# 2. 信用（樣本 2015-08 起，跨多個 regime）
# =============================================================================
mg = df.dropna(subset=["mgn_chg5"])
print("\n" + "=" * 78)
print(f"2. 融資餘額   樣本 {len(mg)} 天  {mg.index.min().date()} ~ {mg.index.max().date()}")
print("=" * 78)
corr_table("信用訊號", [
    ("融資 1日變化 %", "mgn_chg1"),
    ("融資 5日變化 %", "mgn_chg5"),
    ("融資 1日變化 z20", "mgn_z20"),
    ("[對照] 指數dev60", "dev60"),
], mg)

print()
baseline(mg, "全期")
bucket_table("融資 5日變化 %", "mgn_chg5", [-100, -5, -3, -1, 1, 3, 100],
             ["<-5 斷頭", "-5~-3", "-3~-1", "-1~1", "1~3", ">3 加槓桿"], mg)

# =============================================================================
# 3. 去槓桿事件：指數跌 + 融資暴減（洗盤） vs 指數跌 + 融資不減（散戶不認輸）
# =============================================================================
print("\n" + "=" * 78)
print("3. 去槓桿事件  —— 「指數 5 日跌 > 3%」時，融資減不減決定後續")
print("=" * 78)
d = mg.dropna(subset=["ret5", "mgn_chg5"] + BASE_COLS)
falling = d[d["ret5"] < -3]
print(f"  母體：指數 5 日跌 > 3% 的日子 n={len(falling)}")
print(f"{'情境':28} {'n':>5}  " + "  ".join(f"fwd{h:>2}d" for h in (1, 5, 10, 20)))
for label, mask in [
    ("融資也暴減 (5d < -3%)", falling["mgn_chg5"] < -3),
    ("融資小減 (-3% ~ -1%)", (falling["mgn_chg5"] >= -3) & (falling["mgn_chg5"] < -1)),
    ("融資沒減 (>= -1%)", falling["mgn_chg5"] >= -1),
]:
    sub = falling[mask]
    if len(sub) < 5:
        print(f"  {label:26} {len(sub):>5}  (樣本不足)")
        continue
    print(f"  {label:26} {len(sub):>5}  " + "  ".join(_fmt(sub[c].mean()) for c in BASE_COLS))
print(f"  {'[基準] 全期':26} {len(d):>5}  " + "  ".join(_fmt(d[c].mean()) for c in BASE_COLS))

# =============================================================================
# 4. regime 切分：多頭 / 空頭下訊號是否翻臉
# =============================================================================
print("\n" + "=" * 78)
print("4. regime 切分 —— 訊號 → fwd5 相關係數在多/空頭的差異")
print("=" * 78)
for label, sub in [("寬度樣本(2024-04起)", bw), ("信用樣本(2015-08起)", mg)]:
    print(f"\n  [{label}]")
    for regime, mask in [("多頭 TWII>MA60", sub["uptrend"] == True), ("空頭 TWII<MA60", sub["uptrend"] == False)]:
        s = sub[mask]
        parts = []
        for lab, col in [("above_ma20", "pct_above_ma20"), ("mgn_chg5", "mgn_chg5"), ("dev60", "dev60")]:
            dd = s.dropna(subset=[col, "fwd5"])
            parts.append(f"{lab}={dd[col].corr(dd['fwd5']):+.3f}" if len(dd) > 30 else f"{lab}=  n/a")
        print(f"    {regime:16} n={len(s):>4}  " + "  ".join(parts))

# =============================================================================
# 5. 2026-07 那一週：訊號當下的百分位
# =============================================================================
print("\n" + "=" * 78)
print("5. 2026-07 實況 —— 各訊號在自己歷史分布中的百分位")
print("=" * 78)
recent = df.loc["2026-07-13":]
cols = [("pct_advancing", "騰落%"), ("pct_above_ma20", "站上MA20%"),
        ("pct_net_new_high", "淨新高%"), ("dev60", "指數dev60"), ("mgn_chg5", "融資5日%")]
print(f"{'date':12} {'TWII':>8}  " + "  ".join(f"{n:>16}" for _, n in cols))
for d_, r in recent.iterrows():
    cells = []
    for col, _ in cols:
        v = r[col]
        if pd.isna(v):
            cells.append(f"{'n/a':>16}")
        else:
            pctile = (df[col].dropna() < v).mean() * 100
            cells.append(f"{v:>8.1f} ({pctile:>3.0f}%)")
    print(f"{d_.date()!s:12} {r['close']:>8.0f}  " + "  ".join(cells))

print("\n注：括號 = 該讀數在全樣本中的百分位（0% = 史上最低）。")

# =============================================================================
# 6. 合流 (confluence)：單一訊號 r≈0，但「多個獨立訊號同時打到極端」呢？
#    2026-07-30 四個訊號同時落在 2~6 百分位 —— 這是機率上的罕見事件，
#    值得單獨測，因為它跟「任一訊號的線性斜率」是完全不同的假設。
# =============================================================================
print("\n" + "=" * 78)
print("6. 合流訊號 —— 同時有幾個維度落在自身 10 百分位以下")
print("=" * 78)

SIGS = ["pct_above_ma20", "pct_net_new_high", "dev60", "mgn_chg5"]
cf = df.dropna(subset=SIGS + BASE_COLS).copy()
for c in SIGS:
    cf[c + "_p"] = cf[c].rank(pct=True) * 100
cf["n_extreme"] = sum((cf[c + "_p"] < 10).astype(int) for c in SIGS)

print(f"  樣本 {len(cf)} 天  {cf.index.min().date()} ~ {cf.index.max().date()}")
print(f"{'同時極端數':16} {'n':>5}  " + "  ".join(f"fwd{h:>2}d" for h in (1, 5, 10, 20)))
for k in range(5):
    sub = cf[cf["n_extreme"] == k]
    if len(sub) == 0:
        continue
    tag = f"{k} 個" + ("  ←罕見" if k >= 3 else "")
    print(f"  {tag:14} {len(sub):>5}  " + "  ".join(_fmt(sub[c].mean()) for c in BASE_COLS))
print(f"  {'[基準] 全期':14} {len(cf):>5}  " + "  ".join(_fmt(cf[c].mean()) for c in BASE_COLS))

hits = cf[cf["n_extreme"] >= 3]
print(f"\n  >=3 個同時極端的日期 (n={len(hits)}):")
for d_, r in hits.iterrows():
    print(f"    {d_.date()}  TWII={r['close']:>7.0f}  fwd5={_fmt(r['fwd5'])}  fwd20={_fmt(r['fwd20'])}")
