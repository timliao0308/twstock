"""Sliding-window rate limiter for FinMind calls（含多帳號 token pool）。

**額度是同 IP 共用的，不是每帳號一份 —— 多一把 token 不會變快。**
2026-09-04 實測（原本以為是 per-account，錯了）：
- `user_info` 的 `user_count` 確實是各帳號獨立計數（A=400、B=209 同時並存），
  所以光看那個數字會誤以為額度也獨立；
- 但**同一時間兩把 token 打資料 API 都被回 402 `Requests reach the upper limit.`**，
  其中 A 的 `user_count` 只有 400、上限寫 600 —— 「每帳號 600」解釋不了這件事；
- 兩者相加 400+209=609，剛好跨過 600。→ 結論是**同 IP 共用約 600/hr**。

所以本模組的 hour / minute / min-gap 三道限制**全部是全域的**（把所有帳號的時戳
併起來算），token pool 只負責：(a) 輪替讓各帳號的 `user_count` 平均一點，
(b) 保留「未來若從不同 IP 跑」時的擴充空間。**要更快只能提高全域上限或減少呼叫，
不是多加帳號。**

Usage（建議走 Usage（建議走 `make_loader()` + `fetch()`，內建 token 輪替 + timeout + 重試）:
    from etl import finmind_throttle
    dl = finmind_throttle.make_loader()
    for code in codes:
        df = finmind_throttle.fetch(dl.taiwan_stock_per_pbr, stock_id=code, start_date=...)

`make_loader()` 回的是 `PooledLoader`：`dl.taiwan_stock_per_pbr` **不會**馬上綁定
帳號，而是回一個延遲物件，等 `fetch()` 決定好「這一 call 記在哪個帳號頭上」才
綁到該帳號的 DataLoader。**不要自己 `DataLoader()` + `login_by_token()`** ——
那樣所有呼叫都會壓在同一把 token 上，pool 形同虛設。

`fetch()` = `wait_for_slot()`（選帳號 + 等額度）+ 強制 timeout + transient 重試。
**為什麼要 timeout**：FinMind DataLoader 的 method 預設 `timeout=None` → 底層
requests 無 timeout → server 沒回就**無限 hang**（2026-06 foreign 卡死 21 分、
PASS2 valuation/foreign login 504 即此類）。

設定（環境變數）:
    FINMIND_TOKENS  逗號分隔的 token pool（canonical，2026-09 加）
    FINMIND_TOKEN   單把 token（沿用；會被併進 pool 的第一順位）
兩個都設時取聯集並去重，所以 `FINMIND_TOKEN` 可以留著給其他專案/工具用。

**Cross-process safe**：用 `fcntl.flock` 把 read-modify-write 鎖起來，
所以 UI「全部更新」平行跑 chips/valuation/fundamentals 也共享同一個 budget。
（之前用 atomic-rename `.tmp → .json` 時，平行 process 會撞 `.tmp` 檔名，
fundamentals 三次 run 全死在 [Errno 2] No such file。改 flock 解掉。）

**State file 不存 token**：`data/.finmind_calls.json` 以「帳號代號」為 key
（JWT 的 `user_id` claim，解不出來才退回 sha256 前 12 碼），不落地任何密鑰。

Debug:
    python -m etl.finmind_throttle     # 印本地 window + server 端 user_count
"""
from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable

import requests as _requests

STATE_FILE = Path(__file__).resolve().parent.parent / "data" / ".finmind_calls.json"
STATE_VERSION = 2
WINDOW_SECONDS = 3600

# fetch() 的 timeout / 重試（根因修復：FinMind method 預設 timeout=None 會無限 hang）。
# 關鍵是 timeout：FinMind 的 request_get 內部本來就會對 504/timeout/連線重試 10 次，
# 但 timeout=None 時「每一次」session.get 都會無限等 → 第 1 次就卡死（2026-06 foreign
# 卡 21 分即此）。塞 timeout 後每次 attempt 上限 N 秒，10 次內部重試 → 最壞 ~10×timeout。
# 因為 FinMind 已內建 10× 重試，我們這層只補 1 次（針對「內部 10 次全失敗」的整批重試）。
FETCH_TIMEOUT_SEC = 25  # FinMind 正常 1-2s 回；25s 容忍慢但活著的，砍掉真 hang
FETCH_RETRIES = 1  # 我們這層額外重試（共 2 次嘗試）；FinMind 內部已 10× retry
FETCH_RETRY_BASE_SLEEP = 3.0
# transient 訊號。注意 FinMind 內部 10 次重試都失敗後會回 None → caller `.json()` 噴
# `AttributeError: 'NoneType' object has no attribute 'json'`，那就是「網路最終失敗」的
# 偽裝，要當 transient 處理（值得我們這層再給一次全新 attempt）。
_TRANSIENT_HINTS = (
    "timeout", "timed out", "connection", "max retries",
    "500", "502", "503", "504", "gateway", "temporarily",
    "nonetype", "has no attribute 'json'",  # FinMind 內部重試耗盡的偽裝錯誤
)

# ---------------------------------------------------------------------------
# Caps —— **全域**（跨帳號、跨 process 共用一份預算）。見檔頭：額度綁 IP 不綁帳號。
# ---------------------------------------------------------------------------
# FinMind 免費上限是 600/hr，這裡取 400 留安全邊際：我們記到的「1 call」對 FinMind
# 不保證等於 1（library 對單一 `dl.taiwan_stock_*` 可能展開成多個 HTTP request），
# 且我們是 sliding window、對方的窗口切法未知，貼著上限跑會撞牆（實測 575 撞過）。
# 2026-09-04 用 `user_info` 對帳確認我們記的「1 call」對 server 就是 1 call（本地
# 窗口 400 ↔ server `user_count` 400），且實測 400 之下從沒被擋、609 才撞牆，
# 所以全域上限從 400 提到 500，對 600 仍留 100 餘裕（≈ 快 25%）。估錯也不會整批
# 陣亡 —— 下面的 quota-error 退讓會接住（server 才是權威）。
MAX_CALLS = 500
MIN_GAP_SECONDS = 1.0
# 也加 per-minute burst cap（FinMind 似乎有 burst protection）
PER_MINUTE_CAP = 50
PER_MINUTE_WINDOW = 60

USER_INFO_URL = "https://api.web.finmindtrade.com/v2/user_info"

# 撞到 server 端額度上限時，把該帳號本地冷卻多久（秒）再考慮它。
# 存在理由：本地 MAX_CALLS 終究是估的，server 才是權威。撞牆時退讓（換帳號 / 等）
# 遠好過把錯誤丟給呼叫端變成 failed_codes —— 後者正是 2026-09-04 chips 377 檔陣亡
# 的形狀（雖然那次的根因是別的）。
QUOTA_COOLDOWN_SEC = 300
QUOTA_BACKOFF_RETRIES = 3
# FinMind 額度用盡的訊號：request_get 對非 200 會丟
# `Final response status: 402, text: {"msg":"Requests reach the upper limit."...}`；
# 也可能回 200 但沒有 data key → `FinMind API unexpected response: <msg>`。
#
# **狀態碼一定要連著前綴一起比對**。第一版寫成裸字串 "402"/"429" 就誤判了：任何
# 錯誤訊息只要內文出現這三個數字（回應 body、股票代號、日期…）都會中，2026-09-04
# 補抓 chips 時就這樣把一個只用了 209/600 的健康帳號冷凍 5 分鐘。子字串比對用在
# 狀態碼上永遠太寬 —— 這跟本專案「白名單列舉可重試錯誤很脆弱」是同一課。
_QUOTA_STATUS_RE = re.compile(r"final response status:\s*(?:402|429)\b")
_QUOTA_PHRASES = (
    "upper limit", "reach the limit", "request limit",
    "rate limit", "too many requests",
)

# Per-process counters — 不持久化，process 退出就消失。
# 用途：給 etl/run_log 統計這次 run 的 FinMind 用量
_session_calls: list[int] = [0]
_session_wait_sec: list[float] = [0.0]
_session_by_account: dict[str, int] = {}


def session_calls() -> int:
    """How many FinMind calls this process has made (all accounts)."""
    return _session_calls[0]


def session_wait_sec() -> float:
    """累計撞 cap 被 throttle sleep 的秒數（per-hour / per-minute cap）。
    min_gap 的 1s 不計（那是正常 pacing，不算「等 quota」）。"""
    return _session_wait_sec[0]


def session_by_account() -> dict[str, int]:
    """這次 run 每個帳號各打了幾 call（debug / 驗證輪替是否均衡用）。"""
    return dict(_session_by_account)


# ---------------------------------------------------------------------------
# Token pool
# ---------------------------------------------------------------------------
ANONYMOUS_KEY = "anonymous"
_KEY_SAFE = re.compile(r"[^A-Za-z0-9_.@-]")


def pool_tokens() -> list[str]:
    """環境變數裡的 token pool，依序去重。`FINMIND_TOKEN` 排第一順位。"""
    raw = [os.environ.get("FINMIND_TOKEN", "")]
    raw += os.environ.get("FINMIND_TOKENS", "").split(",")
    out: list[str] = []
    for item in raw:
        tok = item.strip()
        if tok and tok not in out:
            out.append(tok)
    return out


def account_key(token: str) -> str:
    """帳號代號 —— 用來當 state file 的 key。**絕不回傳 token 本身。**

    優先取 JWT payload 的 `user_id`（人看得懂、好 debug）；解不出來就退回
    sha256 前 12 碼（仍然穩定、且無法反推 token）。
    """
    if not token:
        return ANONYMOUS_KEY
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
        uid = str(claims.get("user_id") or claims.get("email") or "").strip()
        if uid:
            return _KEY_SAFE.sub("_", uid)[:64]
    except Exception:  # noqa: BLE001 —— 任何解析失敗都退 hash，不該讓限流器掛掉
        pass
    return "sha_" + hashlib.sha256(token.encode()).hexdigest()[:12]


class _PooledMethod:
    """`PooledLoader.<method>` 的延遲綁定物件。

    存在理由：帳號要等 `fetch()` 拿到 slot 那一刻才能決定（哪個帳號先有額度），
    所以屬性存取階段不能就綁死某一個 DataLoader。
    """

    __slots__ = ("_pool", "_name")

    def __init__(self, pool: "PooledLoader", name: str) -> None:
        self._pool = pool
        self._name = name

    @property
    def name(self) -> str:
        return self._name

    def bind(self, key: str) -> Callable[..., Any]:
        return getattr(self._pool.loader_for(key), self._name)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        # 直接呼叫（沒包 fetch）也一樣走節流，避免有人繞過。
        return fetch(self, *args, **kwargs)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<PooledMethod {self._name} over {len(self._pool.keys)} account(s)>"


class PooledLoader:
    """一組 FinMind DataLoader（一把 token 一個），對外看起來像單一 DataLoader。"""

    def __init__(self, tokens: list[str]) -> None:
        from FinMind.data import DataLoader  # 延後 import，讓沒裝 FinMind 的地方也能 import 本模組

        self._loaders: dict[str, Any] = {}
        self.keys: list[str] = []
        for tok in tokens:
            key = account_key(tok)
            if key in self._loaders:
                continue
            try:
                # DataLoader(token=...) 內部會打 user_info 驗證 token（一次），
                # 順便當 fail-fast：壞掉/撤銷的 token 在這裡就會現形。
                self._loaders[key] = DataLoader(token=tok)
            except Exception as exc:  # noqa: BLE001
                # 一把壞 token 不該讓整支 ETL 陣亡，但**必須吵**——靜默掉一半額度
                # 正是本專案吃過三次虧的那種故障形狀。
                print(f"  [finmind] ⚠️  token 登入失敗，已從 pool 移除: {key} ({type(exc).__name__}: {str(exc)[:120]})")
                continue
            self.keys.append(key)
        if not self.keys:
            key = ANONYMOUS_KEY
            self._loaders[key] = DataLoader()
            self.keys.append(key)

    def loader_for(self, key: str) -> Any:
        return self._loaders[key]

    def __getattr__(self, name: str) -> _PooledMethod:
        if name.startswith("_"):
            raise AttributeError(name)
        return _PooledMethod(self, name)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<PooledLoader accounts={self.keys}>"


# import 時就從環境變數推導，讓 `auth_label()` 與「沒走 pool 的舊 call」在
# `make_loader()` 之前也拿得到正確帳號；`make_loader()` 之後會收斂成真正
# 登入成功的那些（壞 token 會被剔掉）。
_active_keys: list[str] = [account_key(t) for t in pool_tokens()] or [ANONYMOUS_KEY]


def make_loader() -> PooledLoader:
    """建立走 token pool 的 loader，並把 pool 註冊給限流器。

    所有 FinMind ETL 都該用這支（取代各模組自己那份 `make_loader()`）。
    """
    tokens = pool_tokens()
    loader = PooledLoader(tokens)
    _active_keys[:] = loader.keys
    return loader


def auth_label() -> str:
    """給 ETL 開頭印的一行狀態，例如
    `WITH 2 TOKENS (account_a, account_b) — 800 calls/hr`。"""
    keys = [k for k in _active_keys if k != ANONYMOUS_KEY]
    if not keys:
        return f"ANONYMOUS — {MAX_CALLS} calls/hr"
    plural = "TOKEN" if len(keys) == 1 else "TOKENS"
    # 上限**不乘帳號數**：額度綁 IP 不綁帳號（見檔頭），多一把 token 不會變快。
    return f"WITH {len(keys)} {plural} ({', '.join(keys)}) — {MAX_CALLS} calls/hr 全域"


# ---------------------------------------------------------------------------
# Sliding-window state（per account）
# ---------------------------------------------------------------------------
class _UnknownStateFormat(Exception):
    """state file 是合法 JSON 但形狀/版本不認得 —— 通常代表有更新版的 process 在寫。"""


# 讀不懂 state file 時的退路：改用「本 process 自己的窗口」。
# **不能退成「視為滿載」**——滿載時 wait_for_slot 不會寫檔，下一輪重讀又是滿載，
# 每輪都往後推 QUOTA_COOLDOWN_SEC，等於永遠睡下去。改用記憶體窗口的話：跨 process
# 的預算共享會失效（每支各自 MAX_CALLS/hr，總量可能超），但 ETL 不會卡死，而且
# 排程本來就是一次跑一支；真的超量也有 quota-error 退讓接住。
_mem_windows: dict[str, list[float]] = {}
_use_memory: list[bool] = [False]


def _fallback_to_memory(reason: str) -> None:
    if not _use_memory[0]:
        _use_memory[0] = True
        print(f"  [throttle] ⚠️  state file 讀不懂（{reason}）→ 本 process 改用記憶體窗口，"
              f"跨 process 預算共享失效（仍各自限流 {MAX_CALLS}/hr）")


def _load_unlocked(f) -> dict[str, list[float]]:
    f.seek(0)
    raw = f.read()
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if isinstance(data, list):
        # v1 格式（單一 token 的裸 list）→ 記到目前 pool 的第一個帳號名下。
        # 遷移當下寧可高估某一帳號的用量，也不要把 400 筆歷史直接丟掉。
        return {_active_keys[0]: [float(t) for t in data]}
    # **絕不讓解析失敗炸到呼叫端**：這個檔案是跨 process 共享的，未來若有人再改格式，
    # 已經在跑的舊 process 會讀到不認得的內容。2026-09-04 就是這樣 —— v1 reader 讀到
    # v2 的 dict，`now - "version"` 直接 TypeError，把當晚 chips 的 377 檔打成 failed。
    # 教訓：共享 state file 的 reader 一律要能吞下任何形狀，並往「保守」的方向退。
    try:
        version = int(data.get("version", 0))
        windows = data.get("windows", {})
        if version > STATE_VERSION or not isinstance(windows, dict):
            raise ValueError(f"unsupported state version {version}")
        return {k: [float(t) for t in v] for k, v in windows.items() if isinstance(v, list)}
    except Exception as exc:  # noqa: BLE001
        raise _UnknownStateFormat(str(exc)) from exc


def _write_unlocked(f, windows: dict[str, list[float]]) -> None:
    f.seek(0)
    f.truncate()
    json.dump({"version": STATE_VERSION, "windows": windows}, f)
    f.flush()


def _decide_wait(timestamps: list[float], now: float) -> tuple[float, bool]:
    """Return (sleep_secs, hit_cap) for ONE account.
    sleep_secs == 0 ⇒ safe to call now.
    hit_cap distinguishes hour/minute cap (counts toward session_wait_sec)
    from min_gap pacing (doesn't count)."""
    fresh = [t for t in timestamps if now - t < WINDOW_SECONDS]
    if len(fresh) >= MAX_CALLS:
        return WINDOW_SECONDS - (now - min(fresh)) + 1.0, True
    in_minute = [t for t in fresh if now - t < PER_MINUTE_WINDOW]
    if len(in_minute) >= PER_MINUTE_CAP:
        return PER_MINUTE_WINDOW - (now - min(in_minute)) + 0.5, True
    if fresh:
        gap = now - max(fresh)
        if gap < MIN_GAP_SECONDS:
            return MIN_GAP_SECONDS - gap, False
    return 0.0, False


def _pick(windows: dict[str, list[float]], keys: list[str], now: float):
    """從 windows 挑一個現在能打的帳號。回 (chosen|None, wait, hit_cap)。
    挑法：現在就能打的當中，取本窗口用得最少的（負載平衡）；都不能打就回最短等待。"""
    # 預算是**全域**的（額度綁 IP 不綁帳號，見檔頭），所以把所有帳號的時戳併起來判。
    merged = [t for ts in windows.values() for t in ts]
    wait, hit_cap = _decide_wait(merged, now)
    if wait > 0:
        return None, wait, hit_cap
    # 有額度 → 挑本窗口用得最少的帳號，讓各帳號的 user_count 平均一點。
    chosen = min(
        keys,
        key=lambda k: (len([t for t in windows.get(k, []) if now - t < WINDOW_SECONDS]),
                       keys.index(k)),
    )
    return chosen, 0.0, False


def _record(windows: dict[str, list[float]], chosen: str, now: float) -> None:
    """記一筆呼叫，並順手清掉已離開窗口的舊時戳（避免 state file 無限長大）。"""
    for k in list(windows):
        windows[k] = [t for t in windows[k] if now - t < WINDOW_SECONDS]
    windows.setdefault(chosen, []).append(now)


def wait_for_slot(only: str | None = None) -> str:
    """Block until a FinMind call is safe under our throttle, record it,
    and return **which account** the call should be billed to.

    每個帳號各有三道限制，依序套用：
    1. Per-hour cap (MAX_CALLS / WINDOW_SECONDS)
    2. Per-minute burst cap (PER_MINUTE_CAP / PER_MINUTE_WINDOW)
    3. Minimum gap between calls (MIN_GAP_SECONDS)

    多帳號時挑「現在就能打、且本窗口用得最少」的那個（負載平衡）；全都要等就睡
    到最早可用的那一刻。`only` 可限定單一帳號（給沒有走 pool 的舊 call 用）。
    """
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    keys = [only] if only else list(_active_keys)
    if not keys:
        keys = [ANONYMOUS_KEY]

    while True:
        now = time.time()
        if _use_memory[0]:
            chosen, wait, hit_cap = _pick(_mem_windows, keys, now)
            if chosen:
                _record(_mem_windows, chosen, now)
        else:
            # 'a+' creates if missing, doesn't truncate; we manage seek/truncate ourselves.
            with STATE_FILE.open("a+") as f:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
                try:
                    try:
                        windows = _load_unlocked(f)
                    except _UnknownStateFormat as exc:
                        _fallback_to_memory(str(exc))
                        continue  # finally 會先解鎖，再回頭走記憶體模式
                    chosen, wait, hit_cap = _pick(windows, keys, now)
                    if chosen:
                        _record(windows, chosen, now)
                        _write_unlocked(f, windows)
                finally:
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        if chosen:
            _session_calls[0] += 1
            _session_by_account[chosen] = _session_by_account.get(chosen, 0) + 1
            return chosen

        # Lock released — sleep outside so other processes can make progress.
        if hit_cap:
            print(f"  [throttle] 全域額度用盡 → sleeping {wait/60:.1f} min")
        time.sleep(wait)
        if hit_cap:
            _session_wait_sec[0] += wait


def mark_quota_exhausted(key: str, cooldown_sec: float = QUOTA_COOLDOWN_SEC) -> None:
    """server 回 402「額度用盡」→ 本地把預算填滿，冷卻 `cooldown_sec` 秒。

    **冷卻是全域的**：額度綁 IP 不綁帳號（見檔頭），撞牆時換另一把 token 一樣被擋，
    所以整份預算一起冷卻才對。第一版只冷卻單一帳號，結果換帳號後馬上又撞、白繞一圈。
    填法是「塞滿 MAX_CALLS 筆、且最舊的那筆剛好在 cooldown 秒後離開窗口」，於是
    `_decide_wait` 自然回一個 ≈cooldown 的等待。`key` 只用來決定記在誰帳上。
    """
    now = time.time()
    full = [now - WINDOW_SECONDS + cooldown_sec] * MAX_CALLS
    if _use_memory[0]:
        _mem_windows.clear()
        _mem_windows[key] = list(full)
        return
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    with STATE_FILE.open("a+") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        try:
            try:
                _load_unlocked(f)   # 只為了偵測「檔案讀不懂」，內容用不到（要整份覆蓋）
            except _UnknownStateFormat as exc:
                _fallback_to_memory(str(exc))
                _mem_windows.clear()
                _mem_windows[key] = list(full)
                return
            _write_unlocked(f, {key: full})   # 清掉其他帳號＝整份預算一起冷卻
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def _is_quota_error(exc: Exception) -> bool:
    """FinMind 端額度用盡 → 該退讓等待，不是這一檔資料有問題。

    誤判的代價不小（會把健康帳號冷凍 QUOTA_COOLDOWN_SEC），所以寧可漏判：
    真的撞牆而沒認出來，只是退回原本的 failed_codes 行為，看得見也補得回來。
    """
    msg = str(exc).lower()
    if _QUOTA_STATUS_RE.search(msg):
        return True
    return any(ph in msg for ph in _QUOTA_PHRASES)


def _is_transient(exc: Exception) -> bool:
    """timeout / 連線中斷 / 5xx gateway 視為暫時性 → 值得重試。
    其他（壞參數、4xx、無資料）視為永久 → 直接 raise 給呼叫端的 per-code 處理。"""
    if isinstance(exc, (_requests.exceptions.Timeout, _requests.exceptions.ConnectionError)):
        return True
    msg = str(exc).lower()
    return any(h in msg for h in _TRANSIENT_HINTS)


def fetch(
    fn: Callable[..., Any],
    *args: Any,
    timeout: int = FETCH_TIMEOUT_SEC,
    retries: int = FETCH_RETRIES,
    **kwargs: Any,
) -> Any:
    """節流 + 選帳號 + 帶 timeout 呼叫 FinMind DataLoader method + transient 重試。

    `fn` 通常是 `make_loader()` 回來的 `PooledLoader` 的 method（如
    `dl.taiwan_stock_shareholding`）——那是延遲綁定物件，等這裡拿到 slot 才決定
    用哪個帳號的 DataLoader 發送。也接受一般 bound method（舊寫法），此時固定
    記在 pool 第一個帳號名下，避免額度統計對不上。

    所有 method 都收 `timeout` kwarg 並轉給底層 requests —— 預設 `None` 會無限
    hang，這裡強制塞 timeout 並對 timeout/連線/5xx 重試（每次重試都重新
    `wait_for_slot()`，因為那是一次新的 HTTP call，要佔節流額度；重試也可能換到
    另一個帳號，正好避開單一帳號的暫時性問題）。

    永久性錯誤（壞參數 / 4xx / 查無資料）直接往外丟，交給呼叫端既有的 per-code
    失敗處理（failed_codes）。
    """
    pooled = isinstance(fn, _PooledMethod)
    quota_left = QUOTA_BACKOFF_RETRIES
    attempt = 0
    while True:
        attempt += 1
        key = wait_for_slot(None if pooled else _active_keys[0])
        target = fn.bind(key) if pooled else fn
        try:
            return target(*args, timeout=timeout, **kwargs)
        except Exception as exc:  # noqa: BLE001 —— 統一判 quota / transient
            # server 說額度滿了：本地估算比對方樂觀。退讓（冷卻該帳號後重派）而不是
            # 把錯誤丟出去 —— 這種錯跟「這一檔沒資料」完全不同，不該進 failed_codes。
            if _is_quota_error(exc) and quota_left > 0:
                quota_left -= 1
                mark_quota_exhausted(key)
                print(f"  [throttle] 撞到 FinMind 端額度上限（{key}）→ 全域冷卻 "
                      f"{QUOTA_COOLDOWN_SEC/60:.0f} 分後重試（剩 {quota_left} 次）")
                attempt -= 1  # 換帳號重打不算一次失敗嘗試
                continue
            if not _is_transient(exc) or attempt >= retries + 1:
                raise
            sleep_s = FETCH_RETRY_BASE_SLEEP * (2 ** (attempt - 1))
            print(
                f"  [finmind] transient ({type(exc).__name__}: {str(exc)[:120]}) "
                f"→ retry {attempt}/{retries} in {sleep_s:.0f}s"
            )
            time.sleep(sleep_s)


def stats() -> dict:
    """For debugging: 每個帳號在目前窗口用掉多少、還剩多少。"""
    now = time.time()
    windows: dict[str, list[float]] = dict(_mem_windows) if _use_memory[0] else {}
    if not _use_memory[0] and STATE_FILE.exists():
        with STATE_FILE.open("r") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_SH)
            try:
                windows = _load_unlocked(f)
            except _UnknownStateFormat:
                windows = {}
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)

    keys = list(dict.fromkeys(list(_active_keys) + list(windows)))
    accounts = {}
    total_used = 0
    for key in keys:
        ts = [t for t in windows.get(key, []) if now - t < WINDOW_SECONDS]
        total_used += len(ts)
        accounts[key] = {
            "in_window": len(ts),
            "oldest_age_sec": int(now - min(ts)) if ts else 0,
        }
    return {
        "accounts": accounts,          # per-account 只是帳面分佈，預算是全域的
        "in_window": total_used,
        "remaining": MAX_CALLS - total_used,
    }


def remote_usage(token: str, timeout: int = 10) -> dict:
    """問 FinMind server 端這把 token 這小時用了幾 call（`user_count`）。

    這支打的是 web host（`api.web.finmindtrade.com`）不是資料 API v4，不佔資料
    quota。用途：驗證我們本地的 sliding window 跟對方帳面對不對得上。
    """
    resp = _requests.get(
        USER_INFO_URL, headers={"Authorization": f"Bearer {token}"}, timeout=timeout
    )
    resp.raise_for_status()
    data = resp.json()
    return {
        "user_id": data.get("user_id"),
        "level": data.get("level_title"),
        "used": data.get("user_count"),
        "limit_hour": data.get("api_request_limit_hour") or data.get("api_request_limit"),
    }


def _main() -> None:  # pragma: no cover —— debug CLI
    tokens = pool_tokens()
    print(f"pool: {len(tokens)} token(s) — {[account_key(t) for t in tokens]}")
    _active_keys[:] = [account_key(t) for t in tokens] or [ANONYMOUS_KEY]
    local = stats()
    print(f"\n本地 sliding window（全域上限 {MAX_CALLS}/hr，跨帳號共用）:")
    for key, info in local["accounts"].items():
        print(f"  {key:<28} used={info['in_window']:>4}  oldest={info['oldest_age_sec']}s")
    print(f"  合計 used={local['in_window']}  remaining={local['remaining']}")
    print("\nFinMind server 端帳面:")
    for tok in tokens:
        try:
            info = remote_usage(tok)
            print(f"  {info['user_id']:<28} used={info['used']:>4}  limit={info['limit_hour']}  ({info['level']})")
        except Exception as exc:  # noqa: BLE001
            print(f"  {account_key(tok):<28} 查詢失敗: {type(exc).__name__}: {str(exc)[:100]}")


if __name__ == "__main__":  # pragma: no cover
    _main()
