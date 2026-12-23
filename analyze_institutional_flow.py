"""全市場三大法人現股買賣超 vs 後續 TAIEX 報酬 實證分析（read-only）。

姊妹腳本：`analyze_market_regime.py`（寬度 + 融資）、`analyze_futures_signals.py`（期貨）。
這支回答一個問題：**「外資大賣」這個讀數，對之後的大盤有沒有資訊？**

設計上刻意防三件本專案踩過的坑：

1. **金額會漂移**。外資單日賣超 2015 年 100 億算大、2026 年 1,000 億才算大（市值與
   成交值都放大了好幾倍）。原始金額對後續報酬的相關，會跟 PC 比那次一樣是兩條漂移
   序列的偽相關。所以主訊號一律用「除以自己過去 250 日 |單日買賣超| 均值」的倍數。
2. **外資賣超跟指數下跌是同一件事的兩面**。賣超期間指數本來就在跌，「大賣之後反彈」
   可能只是「大跌之後反彈」。所以放 dev60（距 60 日均線乖離）當對照組，並做雙重分桶
   看在同樣的乖離下，法人流向還有沒有額外資訊。
3. **單一 regime 樣本**。分年列出觸發次數，全擠在一兩年的結論不算數。

所有 forward 報酬從 t+1 起算（盤後才知道當日買賣超），無 lookahead。

用法: python analyze_institutional_flow.py
"""
from __future__ import annotations

import sqlite3

import pandas as pd

con = sqlite3.connect("data/stocks.db")
twii = pd.read_sql("SELECT date, value close FROM macro_daily WHERE series='TWII' ORDER BY date", con)
inst = pd.read_sql(
    "SELECT date, foreign_net, trust_net, dealer_net, total_net "
    "FROM market_institutional_daily ORDER BY date", con)
con.close()

for d in (twii, inst):
    d["date"] = pd.to_datetime(d["date"])

t = twii.set_index("date").sort_index()
t["ret"] = t["close"].pct_change()
HORIZONS = (5, 10, 20, 60)
for h in HORIZONS:
    t[f"fwd{h}"] = (t["close"].shift(-h) / t["close"] - 1) * 100
t["ma60"] = t["close"].rolling(60).mean()
t["dev60"] = (t["close"] / t["ma60"] - 1) * 100
t["ret20"] = t["close"].pct_change(20) * 100
t["uptrend"] = t["close"] > t["close"].rolling(200).mean()

df = t.join(inst.set_index("date"), how="inner")
for who in ("foreign", "trust", "dealer", "total"):
    df[who] = df[f"{who}_net"] / 1e8  # 億
    # 尺度：自己過去 250 日 |單日| 均值（shift(1) 不含當日）
    scale = df[who].abs().rolling(250).mean().shift(1)
    for w in (1, 5, 20):
        s = df[who].rolling(w).sum()
        df[f"{who}_{w}"] = s
        df[f"{who}_{w}n"] = s / scale  # 幾個「平常日」的量

# 外資連賣天數（含當日）
sell = (df["foreign"] < 0).astype(int)
df["f_sell_streak"] = sell.groupby((sell == 0).cumsum()).cumsum()

FWD = [f"fwd{h}" for h in HORIZONS]


def _fmt(v) -> str:
    return "  n/a " if pd.isna(v) else f"{v:+6.2f}"


def base(sub: pd.DataFrame) -> str:
    return "  ".join(f"{c}={_fmt(sub[c].mean())}" for c in FWD)


def corr_table(title: str, sigs: list[str], sub: pd.DataFrame) -> None:
    print(f"\n=== {title} — 相關係數（|r|<0.1 ≈ 無預測力）n={len(sub)} ===")
    print(f"{'signal':<16}" + "".join(f"{c:>9}" for c in FWD))
    for s in sigs:
        print(f"{s:<16}" + "".join(f"{sub[s].corr(sub[c]):>+9.3f}" for c in FWD))


def bucket_table(title: str, col: str, bins: list[float], sub: pd.DataFrame) -> None:
    print(f"\n=== {title} ===")
    print(f"{'bucket':<22}{'n':>6}" + "".join(f"{c:>9}" for c in FWD) + f"{'win20':>8}")
    cut = pd.cut(sub[col], bins=[-float('inf')] + bins + [float('inf')])
    for b, g in sub.groupby(cut, observed=True):
        print(f"{str(b):<22}{len(g):>6}" + "".join(f"{_fmt(g[c].mean()):>9}" for c in FWD)
              + f"{(g['fwd20'] > 0).mean() * 100:>7.0f}%")
    print(f"{'(基準)':<22}{len(sub):>6}" + "".join(f"{_fmt(sub[c].mean()):>9}" for c in FWD)
          + f"{(sub['fwd20'] > 0).mean() * 100:>7.0f}%")


valid = df.dropna(subset=["foreign_20n", "dev60"])
print(f"樣本：{valid.index.min().date()} ~ {valid.index.max().date()}，{len(valid)} 天")
print("基準  " + base(valid))

# ---------- 0. 漂移檢查 ----------
print("\n=== 0. 漂移檢查：|外資單日買賣超| 年均（億）—— 證明原始金額不可跨年比較 ===")
print(df.groupby(df.index.year)["foreign"].apply(lambda s: s.abs().mean()).round(0).to_string())

# ---------- 1. 線性相關 ----------
corr_table("1a. 原始金額（會漂移）", ["foreign_1", "foreign_5", "foreign_20", "trust_20", "total_20"], valid)
corr_table("1b. 去尺度後（主訊號）",
           ["foreign_1n", "foreign_5n", "foreign_20n", "trust_20n", "dealer_20n", "total_20n",
            "f_sell_streak", "dev60", "ret20"], valid)
corr_table("1c. 去尺度 — 空頭（收盤 < MA200）", ["foreign_5n", "foreign_20n", "trust_20n", "dev60"],
           valid[~valid["uptrend"]])
corr_table("1d. 去尺度 — 多頭（收盤 > MA200）", ["foreign_5n", "foreign_20n", "trust_20n", "dev60"],
           valid[valid["uptrend"]])

# ---------- 2. 分桶 ----------
bucket_table("2a. 外資 20 日累計（單位：平常日倍數）", "foreign_20n", [-10, -6, -3, 0, 3, 6], valid)
bucket_table("2b. 外資 5 日累計（單位：平常日倍數）", "foreign_5n", [-4, -2.5, -1, 0, 1, 2.5], valid)
bucket_table("2c. 外資連賣天數", "f_sell_streak", [0, 2, 4, 7, 10], valid)
bucket_table("2d. 投信 20 日累計（平常日倍數）", "trust_20n", [-5, 0, 5, 10, 15], valid)
bucket_table("2e. 對照組：dev60（%）", "dev60", [-8, -4, 0, 4, 8], valid)

# ---------- 3. 雙重分桶：同樣乖離下，外資流向還有沒有資訊 ----------
print("\n=== 3. 雙重分桶：dev60 × 外資 20 日（fwd20 平均 / n）===")
print("如果每一橫列左右差不多 → 外資流向只是「指數跌了」的另一種說法，沒有額外資訊")
dv = pd.cut(valid["dev60"], bins=[-float("inf"), -4, 0, 4, float("inf")],
            labels=["dev<-4", "-4~0", "0~4", "dev>4"])
fl = pd.cut(valid["foreign_20n"], bins=[-float("inf"), -6, -2, 2, float("inf")],
            labels=["重賣<-6", "賣-6~-2", "持平", "買>2"])
piv_m = valid.pivot_table(index=dv, columns=fl, values="fwd20", aggfunc="mean", observed=False)
piv_n = valid.pivot_table(index=dv, columns=fl, values="fwd20", aggfunc="count", observed=False)
print(f"{'':<10}" + "".join(f"{str(c):>18}" for c in piv_m.columns))
for idx in piv_m.index:
    print(f"{str(idx):<10}" + "".join(
        f"{_fmt(piv_m.loc[idx, c]):>10} (n={int(piv_n.loc[idx, c]):>4})" for c in piv_m.columns))

# ---------- 4. 分年穩健性 ----------
print("\n=== 4. 分年：外資 20 日 < -6 倍（重賣）觸發的 fwd20 ===")
heavy = valid[valid["foreign_20n"] < -6]
yr = heavy.groupby(heavy.index.year).agg(n=("fwd20", "size"), fwd20=("fwd20", "mean"),
                                         fwd60=("fwd60", "mean"))
print(yr.round(2).to_string())
print(f"合計 n={len(heavy)}  " + base(heavy))

# ---------- 5. 賣壓「收手」是不是比「大賣」本身有用 ----------
print("\n=== 5. 重賣後收手：20 日 < -6 倍 且 當日買賣超 > -0.3 倍（幾乎停手或轉買）===")
ease = valid[(valid["foreign_20n"] < -6) & (valid["foreign_1n"] > -0.3)]
still = valid[(valid["foreign_20n"] < -6) & (valid["foreign_1n"] <= -0.3)]
print(f"收手   n={len(ease):>4}  " + base(ease) + f"  win20={(ease['fwd20'] > 0).mean() * 100:.0f}%")
print(f"續賣   n={len(still):>4}  " + base(still) + f"  win20={(still['fwd20'] > 0).mean() * 100:.0f}%")
print(f"基準   n={len(valid):>4}  " + base(valid) + f"  win20={(valid['fwd20'] > 0).mean() * 100:.0f}%")

# ---------- 5b. 極端尾部 + 去趨勢 ----------
# 外資長期結構性賣超（2a 的「< -10 倍」佔了 26% 的日子），所以再看兩件事：
# (1) 真正的尾部（歷史最低 5% / 2%）；(2) 減掉自己 250 日均值後的 z-score。
bucket_table("5b-1. 外資 20 日 — 極端尾部（平常日倍數）", "foreign_20n", [-30, -22, -16, -10], valid)
m = valid["foreign_20n"].rolling(250).mean().shift(1)
sd = valid["foreign_20n"].rolling(250).std().shift(1)
valid = valid.assign(foreign_20z=(valid["foreign_20n"] - m) / sd)
vz = valid.dropna(subset=["foreign_20z"])
corr_table("5b-2. 外資 20 日 z-score（去趨勢）", ["foreign_20z"], vz)
bucket_table("5b-3. 外資 20 日 z-score 分桶", "foreign_20z", [-2, -1, 0, 1, 2], vz)
tail = valid[valid["foreign_20n"] < -22]
print("\n5b-4. 外資 20 日 < -22 倍 的分年觸發：")
print(tail.groupby(tail.index.year).agg(n=("fwd20", "size"), fwd5=("fwd5", "mean"),
                                        fwd20=("fwd20", "mean"), fwd60=("fwd60", "mean")).round(2).to_string())

# ---------- 6. 目前讀數 ----------
last = df.dropna(subset=["foreign_20n"]).iloc[-1]
print(f"\n=== 目前（{df.index[-1].date()}）===")
print(f"外資 當日 {last['foreign']:+.0f} 億 ({last['foreign_1n']:+.2f}x) · 5日 {last['foreign_5']:+.0f} 億 "
      f"({last['foreign_5n']:+.2f}x) · 20日 {last['foreign_20']:+.0f} 億 ({last['foreign_20n']:+.2f}x) · "
      f"連賣 {int(last['f_sell_streak'])} 天")
pct = (valid["foreign_20n"] < last["foreign_20n"]).mean() * 100
print(f"外資 20 日去尺度讀數在歷史 {pct:.1f} 百分位 · dev60 {last['dev60']:+.2f}%")
