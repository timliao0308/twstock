"""Tiny argv helpers for ETL scripts.

開發筆記 says "No CLI framework yet" — these are 5-line shims so each
ETL script doesn't reinvent the same parsing.
"""
from __future__ import annotations


def parse_int_arg(argv: list[str], name: str, default: int) -> int:
    """`--lookback-months 24` or `--lookback-months=24`. Returns default if absent."""
    for i, a in enumerate(argv):
        if a == name and i + 1 < len(argv):
            return int(argv[i + 1])
        if a.startswith(name + "="):
            return int(a.split("=", 1)[1])
    return default


def parse_float_arg(argv: list[str], name: str, default: float) -> float:
    for i, a in enumerate(argv):
        if a == name and i + 1 < len(argv):
            return float(argv[i + 1])
        if a.startswith(name + "="):
            return float(a.split("=", 1)[1])
    return default


def parse_bool_flag(argv: list[str], name: str) -> bool:
    """`--force` etc — present = True, absent = False."""
    return name in argv


def resolve_codes(argv: list[str], parse_codes_arg) -> list[str]:
    """Resolve which stock codes an ETL should run on.

    Priority: --codes > --from-universe > watchlist.
    `parse_codes_arg` is passed in to avoid this module depending on each
    ETL's local copy / on db.py at import time.

    --from-universe 一律併入「關注清單 ∪ 持股」的普通股（`load_followed_common_codes`）：
    市值門檻只界定選股母體，使用者在看的股票跌破門檻也要繼續更新。
    """
    override = parse_codes_arg(argv)
    if override is not None:
        return override
    universe_min = parse_float_arg(argv, "--from-universe", -1.0)
    if universe_min >= 0:
        # Deferred import to avoid cycle (etl.db imports nothing from cli today).
        from etl.db import load_followed_common_codes, load_universe_by_market_cap

        codes = load_universe_by_market_cap(universe_min)
        in_universe = set(codes)
        extra = [c for c in load_followed_common_codes() if c not in in_universe]
        print(f"  [universe] {len(codes)} codes with market_cap >= {universe_min:g} 億"
              + (f" + {len(extra)} 關注/持股（低於門檻）" if extra else ""))
        return codes + extra
    from etl.db import load_watchlist

    return load_watchlist()
