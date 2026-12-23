"""期貨訊號 vs 後續大盤(TAIEX)報酬 實證分析(read-only)。

訊號(都用收盤後資料、forward 從 t+1 起算,無 lookahead):
  E  期現價差 basis = TX近月收盤 − TAIEX(TWII)；raw % + 20d z-score
  B  外資期貨 net_oi 的 20d z-score(去趨勢,修正「水位是避險假象」)
  A  cross-check 一致性:外資期貨Δoi 與 外資現貨net(全市場,元)同向
  C  投信 net_oi z-score / Δoi(不同行為者對照)
  D  regime 切分(TAIEX 在 60d MA 上/下)重測最佳訊號

用法: python analyze_futures_signals.py
"""
from __future__ import annotations
import sqlite3
import numpy as np
import pandas as pd

con = sqlite3.connect("data/stocks.db")

# --- 大盤:真 TAIEX(TWII) ---
twii = pd.read_sql("SELECT date, value close FROM macro_daily WHERE series='TWII' ORDER BY date", con)
twii["date"] = pd.to_datetime(twii["date"]); twii = twii.set_index("date").sort_index()
twii["ret"] = twii["close"].pct_change()

# forward 累積報酬(t+1..t+h)
for h in (1, 3, 5):
    twii[f"fwd{h}"] = twii["ret"].iloc[::-1].rolling(h).sum().iloc[::-1].shift(-1)

# --- 期貨價 + basis ---
fp = pd.read_sql("SELECT date, close fclose FROM futures_price_daily WHERE contract='TX' ORDER BY date", con)
fp["date"] = pd.to_datetime(fp["date"]); fp = fp.set_index("date").sort_index()

# --- 期貨 OI(外資/投信) ---
fo = pd.read_sql("SELECT date, institution, net_oi FROM futures_daily WHERE contract='TX'", con)
fo["date"] = pd.to_datetime(fo["date"])
foi = fo.pivot(index="date", columns="institution", values="net_oi").sort_index()

# --- 全市場現貨三大法人(元) ---
mi = pd.read_sql("SELECT date, foreign_net, trust_net FROM market_institutional_daily", con)
mi["date"] = pd.to_datetime(mi["date"]); mi = mi.set_index("date").sort_index()
con.close()

df = twii[["close", "ret", "fwd1", "fwd3", "fwd5"]].join(fp, how="left").join(foi, how="left").join(
    mi.rename(columns={"foreign_net": "spot_foreign", "trust_net": "spot_trust"}), how="left")

# 訊號工程
df["basis"] = df["fclose"] - df["close"]
df["basis_pct"] = df["basis"] / df["close"] * 100
def z(s, w=20):
    return (s - s.rolling(w).mean()) / s.rolling(w).std()
df["basis_z"] = z(df["basis_pct"])
df["foi_z"] = z(df["foreign"])
df["foi_d"] = df["foreign"].diff()
df["tru_z"] = z(df["trust"])
df["tru_d"] = df["trust"].diff()

def corr_line(label, sig):
    d = df.dropna(subset=[sig, "fwd1", "fwd5"])
    rs = [f"fwd{h}d r={d[sig].corr(d[f'fwd{h}']):+.3f}" for h in (1, 3, 5)]
    return f"  {label:30} (n={len(d):3})  " + "  ".join(rs)

print("=== 相關係數:訊號 → 後續 TAIEX 報酬(|r|<0.1 ≈ 無預測力)===")
print(corr_line("E basis_pct(逆價差<0)", "basis_pct"))
print(corr_line("E basis_z(去趨勢)", "basis_z"))
print(corr_line("B 外資OI z-score", "foi_z"))
print(corr_line("  外資OI 當日Δ", "foi_d"))
print(corr_line("C 投信OI z-score", "tru_z"))
print(corr_line("C 投信OI 當日Δ", "tru_d"))

def quintile(label, sig, h=5):
    d = df.dropna(subset=[sig, f"fwd{h}"]).copy()
    try:
        d["q"] = pd.qcut(d[sig], 5, labels=["Q1低", "Q2", "Q3", "Q4", "Q5高"])
    except ValueError:
        print(f"\n[{label}] 無法分組(值重複過多)"); return
    t = d.groupby("q", observed=True)[f"fwd{h}"].agg(["size", "mean"])
    t["mean"] = (t["mean"] * 100).round(2)
    print(f"\n=== {label}:五分位 vs 後續{h}日平均報酬(%) ===")
    print(t.rename(columns={"size": "n", "mean": f"avg_fwd{h}"}).to_string())

quintile("E basis_z", "basis_z")
quintile("B 外資OI z-score", "foi_z")
quintile("C 投信OI z-score", "tru_z")

# A cross-check 一致性
d = df.dropna(subset=["foi_d", "spot_foreign", "fwd5"]).copy()
both_short = (d["foi_d"] < 0) & (d["spot_foreign"] < 0)
both_long = (d["foi_d"] > 0) & (d["spot_foreign"] > 0)
diverge = ~(both_short | both_long)
print("\n=== A cross-check:外資 期貨Δoi × 現貨net 一致性 vs 後續5日報酬(%) ===")
for label, mask in [("都偏空(期空+現賣)", both_short), ("都偏多(期多+現買)", both_long), ("背離(純避險/雜訊)", diverge)]:
    sub = d[mask]["fwd5"]
    print(f"  {label:20} n={len(sub):3}  avg_fwd5={sub.mean()*100:+.2f}%")

# D regime
df["ma60"] = df["close"].rolling(60).mean()
df["uptrend"] = df["close"] > df["ma60"]
print("\n=== D regime:最佳訊號(basis_z)在多/空頭分別的相關 ===")
for name, mask in [("多頭(TAIEX>60MA)", df["uptrend"] == True), ("空頭(TAIEX<60MA)", df["uptrend"] == False)]:
    d2 = df[mask].dropna(subset=["basis_z", "fwd5"])
    if len(d2) > 10:
        print(f"  {name:18} n={len(d2):3}  basis_z→fwd5 r={d2['basis_z'].corr(d2['fwd5']):+.3f}  | foi_z→fwd5 r={d2['foi_z'].corr(d2['fwd5']):+.3f}")
