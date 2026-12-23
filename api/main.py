from __future__ import annotations

import os
from pathlib import Path
from typing import List, Optional
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from api import auth, jobs, services

# 自架 cookie auth（2026-05-16 取代 CF Access）。
# 詳見 api/auth.py。protected route 用 Depends(auth.require_role("friend"|"admin"))。

# CORS 由 env 控制，多個 origin 用逗號分隔。預設允許本機 vite。
# 注意：用 cookie auth + cross-origin 必須 allow_credentials=True，且
# allow_origins 不能是 "*"。production 要明確列 https://twstock.tcoredata.com。
_default_origins = "http://localhost:5173,http://127.0.0.1:5173"
CORS_ORIGINS = [
    o.strip()
    for o in os.environ.get("CORS_ORIGINS", _default_origins).split(",")
    if o.strip()
]

app = FastAPI(title="Follow the Tim")

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ─────────────────────────────────────────────────────────────────────
# 自架 Auth Endpoints
# ─────────────────────────────────────────────────────────────────────
class LoginRequest(BaseModel):
    username: str
    password: str


@app.post("/api/auth/login")
def post_login(body: LoginRequest, response: Response) -> dict:
    user = auth.authenticate(body.username, body.password)
    if not user:
        # 統一回 401 + 模糊訊息，不洩漏「帳號不存在 vs 密碼錯」的差別
        raise HTTPException(status_code=401, detail="帳號或密碼錯誤")
    auth.issue_cookie(
        response,
        user_id=user["user_id"],
        username=user["username"],
        role=user["role"],
    )
    return {"username": user["username"], "role": user["role"]}


@app.post("/api/auth/logout")
def post_logout(response: Response) -> dict:
    auth.clear_cookie(response)
    return {"ok": True}


@app.get("/api/auth/me")
def get_auth_me(user: Optional[dict] = Depends(auth.current_user)) -> dict:
    if user is None:
        return {"authenticated": False}
    return {"authenticated": True, "username": user["u"], "role": user["role"]}


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


@app.post("/api/auth/change-password")
def post_change_password(
    body: ChangePasswordRequest,
    user: dict = Depends(auth.require_role("friend")),
) -> dict:
    """已登入使用者改自己的密碼。需驗舊密碼。
    cookie 是 stateless（不綁 password_hash），所以改完別處 session 仍有效；
    這跟既有設計一致，先不做「強制其他裝置登出」。
    """
    import bcrypt
    from etl.db import connect

    if len(body.new_password) < 8:
        raise HTTPException(status_code=400, detail="新密碼至少 8 字")
    if body.new_password == body.current_password:
        raise HTTPException(status_code=400, detail="新密碼不能跟舊密碼相同")

    username = user["u"]
    conn = connect()
    try:
        row = conn.execute(
            "SELECT user_id, password_hash FROM users WHERE username = ?",
            (username,),
        ).fetchone()
        if not row:
            # cookie 帶有 username 但 DB 找不到（理論上不會發生，除非帳號被刪）
            raise HTTPException(status_code=404, detail="帳號不存在")
        if not auth.verify_password(body.current_password, row[1]):
            raise HTTPException(status_code=401, detail="舊密碼錯誤")
        new_hash = bcrypt.hashpw(
            body.new_password.encode("utf-8"), bcrypt.gensalt()
        ).decode("utf-8")
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE username = ?",
            (new_hash, username),
        )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def _split_codes(codes: str) -> List[str]:
    return [c.strip() for c in codes.split(",") if c.strip()]


@app.get("/api/health")
def health() -> dict:
    return {"ok": True}


# /api/me 為向後相容前端老 client 而保留；新前端用 /api/auth/me
@app.get("/api/me")
def get_me(user: Optional[dict] = Depends(auth.current_user)) -> dict:
    if user is None:
        return {"email": None, "is_admin": False, "mode": "anonymous"}
    return {
        "email": user.get("u"),
        "is_admin": user.get("role") == "admin",
        "mode": user.get("role", "anonymous"),
    }


@app.get("/api/defaults")
def get_defaults() -> dict:
    return services.DEFAULTS


@app.get("/api/signals")
def get_signals(
    codes: str = Query("", description="comma-separated stock codes; empty = empty result"),
    lookback_months: int = Query(services.DEFAULTS["lookback_months"], ge=1, le=24),
    near_support_pct: float = Query(services.DEFAULTS["near_support_pct"], ge=0.1, le=20.0),
    trend_window: int = Query(services.DEFAULTS["trend_window"], ge=3, le=60),
    bounce_lookback_days: int = Query(services.DEFAULTS["bounce_lookback_days"], ge=1, le=20),
    volume_ma_window: int = Query(services.DEFAULTS["volume_ma_window"], ge=3, le=60),
    revenue_lookback_months: int = Query(services.DEFAULTS["revenue_lookback_months"], ge=1, le=12),
    revenue_yoy_threshold: float = Query(services.DEFAULTS["revenue_yoy_threshold"], ge=-100.0, le=100.0),
) -> dict:
    t = services.Thresholds(
        lookback_months=lookback_months,
        near_support_pct=near_support_pct,
        trend_window=trend_window,
        bounce_lookback_days=bounce_lookback_days,
        volume_ma_window=volume_ma_window,
        revenue_lookback_months=revenue_lookback_months,
        revenue_yoy_threshold=revenue_yoy_threshold,
    )
    return services.signals(t, _split_codes(codes))


@app.get("/api/watchlist/dashboard")
def get_watchlist_dashboard(
    codes: str = Query("", description="comma-separated stock codes; empty = empty result"),
) -> dict:
    return services.watchlist_dashboard(_split_codes(codes))


# ── Per-user 關注清單（綁登入帳號，跨裝置同步；2026-06）────────────────────
class _UserWatchlistMetaBody(BaseModel):
    """PATCH per-code metadata（note 自由備註）。note 沒給 = 不動、給 null/空字串 = 清空。
    held 已改為依實際持股自動判定，不再經此手動設定（保留欄位向後相容、後端忽略）。"""

    held: Optional[bool] = None  # deprecated：保留向後相容、後端不再寫入
    note: Optional[str] = None


def _user_watchlist_payload(uid: int) -> dict:
    """組關注清單回應：codes（手動成員）/ holdings（該 owner 實際持股）/ items（held 由
    實際持股自動判定，覆蓋 DB 舊手動值；note 仍手動）。GET / 單檔 PUT / DELETE 共用。"""
    from etl.db import (
        get_user_portfolio_owner,
        load_portfolio_codes_for_owner,
        load_user_watchlist_items,
    )

    items = load_user_watchlist_items(uid)
    owner = get_user_portfolio_owner(uid)
    holdings = load_portfolio_codes_for_owner(owner) if owner else []
    held_set = set(holdings)
    for it in items:
        it["held"] = it["code"] in held_set
    return {
        "codes": [it["code"] for it in items],
        "items": items,
        "holdings": holdings,
    }


@app.get("/api/user/watchlist")
def get_user_watchlist(
    user: dict = Depends(auth.require_any_role({"friend", "admin", "family"})),
) -> dict:
    """目前登入者的關注清單。
    - codes：手動關注成員（前端 membership；增刪走單檔 PUT / DELETE）。
    - holdings：該帳號綁定 owner 的實際持股代號（含 ETF）。held 由此自動判定，**不再手動標**。
    - items：每檔 {code, held(=在 holdings), note}。note 仍為手動自由備註。
    未登入 → 401（前端 fallback 走 localStorage / viewer 模式）。"""
    return _user_watchlist_payload(int(user["uid"]))


@app.put("/api/user/watchlist")
def put_user_watchlist_gone() -> None:
    """**已移除（2026-09）**：整批覆寫會讓過時的 client（另一台裝置、沒重新整理的
    分頁）把使用者早已刪掉的股票寫回來。改用下面的單檔 PUT / DELETE。
    回 410 而不是直接拿掉路由，讓還跑著舊版前端的分頁得到明確的失敗、而不是 405。"""
    raise HTTPException(
        status_code=410,
        detail="bulk overwrite removed; use PUT/DELETE /api/user/watchlist/{code}",
    )


@app.put("/api/user/watchlist/{code}")
def add_user_watchlist(
    code: str,
    user: dict = Depends(auth.require_any_role({"friend", "admin", "family"})),
) -> dict:
    """把單檔加入目前登入者的關注清單（idempotent）。回完整清單供前端對齊。"""
    from etl.db import add_user_watchlist_code

    uid = int(user["uid"])
    add_user_watchlist_code(uid, code)
    return {"ok": True, **_user_watchlist_payload(uid)}


@app.delete("/api/user/watchlist/{code}")
def remove_user_watchlist(
    code: str,
    user: dict = Depends(auth.require_any_role({"friend", "admin", "family"})),
) -> dict:
    """從目前登入者的關注清單移除單檔（idempotent，note 一併刪除）。"""
    from etl.db import remove_user_watchlist_code

    uid = int(user["uid"])
    remove_user_watchlist_code(uid, code)
    return {"ok": True, **_user_watchlist_payload(uid)}


@app.patch("/api/user/watchlist/{code}")
def patch_user_watchlist_meta(
    code: str,
    body: _UserWatchlistMetaBody,
    user: dict = Depends(auth.require_any_role({"friend", "admin", "family"})),
) -> dict:
    """更新單檔的自由備註（note）。code 不在清單 → 404。
    held 已改為依實際持股自動判定，body.held 後端忽略、不再寫入。"""
    from etl.db import set_user_watchlist_meta

    fields = body.model_dump(exclude_unset=True)
    if "note" not in fields:
        return {"ok": True}  # 只送了 deprecated 的 held → 無事可做
    ok = set_user_watchlist_meta(
        int(user["uid"]),
        code,
        held=None,  # 不再手動寫入持有 flag
        note=fields.get("note"),
        set_note=True,
    )
    if not ok:
        raise HTTPException(status_code=404, detail=f"{code} not in watchlist")
    return {"ok": True}


@app.get("/api/conferences")
def get_conferences(
    codes: str = Query("", description="comma-separated stock codes"),
    days_back: int = Query(30, ge=1, le=180),
) -> dict:
    return services.investor_conferences(_split_codes(codes), days_back=days_back)


@app.post("/api/conferences/upload")
async def post_conference_upload(
    stock_id: str = Form(...),
    source_serial: int = Form(...),
    pdf: UploadFile = File(...),
    _admin: dict = Depends(auth.require_role("admin")),
) -> dict:
    """Upload a 法說會 PDF; backend extracts text + summarizes via Gemini.
    Synchronous, takes ~5-10 sec to return.
    """
    pdf_bytes = await pdf.read()
    if not pdf_bytes:
        raise HTTPException(status_code=400, detail="empty file")
    if len(pdf_bytes) > 30 * 1024 * 1024:  # 30 MB sanity cap
        raise HTTPException(status_code=400, detail="PDF too large (>30MB)")
    try:
        return services.upload_conference_pdf(
            stock_id=stock_id.strip(),
            source_serial=source_serial,
            pdf_bytes=pdf_bytes,
            original_filename=pdf.filename or "upload.pdf",
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/picks")
def get_picks(
    limit: int = Query(20, ge=1, le=100),
    min_cap_yi: float = Query(100, ge=0, le=100000),
    lookback_months: int = Query(services.DEFAULTS["lookback_months"], ge=1, le=24),
    near_support_pct: float = Query(services.DEFAULTS["near_support_pct"], ge=0.1, le=20.0),
    bounce_lookback_days: int = Query(services.DEFAULTS["bounce_lookback_days"], ge=1, le=20),
    _: dict = Depends(auth.require_role("friend")),
) -> dict:
    t = services.Thresholds(
        lookback_months=lookback_months,
        near_support_pct=near_support_pct,
        bounce_lookback_days=bounce_lookback_days,
    )
    return services.weekly_picks(t, limit=limit, min_cap_yi=min_cap_yi)


@app.get("/api/picks/core")
def get_core_picks(
    limit: int = Query(20, ge=1, le=50),
    min_cap_yi: float = Query(1000, ge=100, le=100000),
    _: dict = Depends(auth.require_role("friend")),
) -> dict:
    """核心價值 (Core-Value)：大型權值股的『估值合理 + 體質穩健』screener。"""
    t = services.Thresholds()
    return services.weekly_core_picks(t, limit=limit, min_cap_yi=min_cap_yi)


@app.get("/api/picks/growth")
def get_growth_picks(
    limit: int = Query(15, ge=1, le=50),
    min_cap_yi: float = Query(500, ge=100, le=100000),
    _: dict = Depends(auth.require_role("friend")),
) -> dict:
    """核心成長 (Core-Growth)：成長型權值股（半導體 / AI 伺服器 / IC 設計）screener。
    強調毛利率擴張、PEG、Capex 投資未來；不要求估值便宜。"""
    t = services.Thresholds()
    return services.weekly_growth_picks(t, limit=limit, min_cap_yi=min_cap_yi)


@app.get("/api/picks/breakout")
def get_breakout_picks(
    limit: int = Query(15, ge=1, le=50),
    min_cap_yi: float = Query(100, ge=0, le=100000),
    _: dict = Depends(auth.require_role("friend")),
) -> dict:
    """強勢創高 (Breakout)：營收爆發 + 股價創新高 + 帶量上攻 + 法人急買的飆股。
    買貴賣更貴；右側交易，不買破底；strong tag 門檻嚴格（同動能）。"""
    t = services.Thresholds()
    return services.weekly_breakout_picks(t, limit=limit, min_cap_yi=min_cap_yi)


@app.get("/api/picks/emerging")
def get_emerging_picks(
    limit: int = Query(15, ge=1, le=50),
    min_cap_yi: float = Query(50, ge=0, le=100000),
    max_cap_yi: float = Query(500, ge=0, le=1000000),
    _: dict = Depends(auth.require_role("friend")),
) -> dict:
    """初升成長 (Emerging)：小中型成長股「初升段」—— 基本面剛轉強加速 + 估值還沒
    re-rate + 股價剛起漲未過熱。填補前四模式因市值門檻 + 估值紀律看不到的早期成長。"""
    t = services.Thresholds()
    return services.weekly_emerging_picks(
        t, limit=limit, min_cap_yi=min_cap_yi, max_cap_yi=max_cap_yi
    )


@app.get("/api/picks/score")
def get_picks_score(
    code: str = Query(..., min_length=1, max_length=10),
    _: dict = Depends(auth.require_role("friend")),
) -> dict:
    """單檔評分。同時回傳動能 + 核心兩種模式的分數，給 UI 上的個股查分卡用。"""
    t = services.Thresholds()
    out = services.score_stock(code.strip(), t)
    if out is None:
        raise HTTPException(status_code=404, detail=f"{code} 沒有足夠資料（< 60 個交易日）")
    return out


@app.get("/api/portfolio")
def get_portfolio(_: dict = Depends(auth.require_any_role({"admin", "family"}))) -> dict:
    """家庭持股總覽，依持有人分區塊、ETF 置底，每檔損益 + 五模式 tag + 風險 badge。
    僅限 admin 與 family。持股由 etl/sync_portfolio.py 每日從 ExpenseTracker 同步。"""
    return services.portfolio_overview(services.Thresholds())


@app.get("/api/portfolio/lookthrough")
def get_portfolio_lookthrough(
    owner: Optional[str] = Query(None),
    top: int = Query(30, ge=5, le=200),
    _: dict = Depends(auth.require_any_role({"admin", "family"})),
) -> dict:
    """穿透式曝險：把 ETF 拆開，算「這些錢實際上壓在哪幾檔股票」（2026-08）。

    一定要看 `coverage` —— 沒有 adapter 的投信與槓桿型 ETF 會被略過，涵蓋率不到 100%
    時這張表只是部分視圖。
    """
    return services.portfolio_lookthrough(owner=owner, top=top)


@app.get("/api/stocks/{code}")
def get_stock(
    code: str,
    lookback_months: int = Query(services.DEFAULTS["lookback_months"], ge=1, le=24),
    trend_window: int = Query(services.DEFAULTS["trend_window"], ge=3, le=60),
) -> dict:
    detail = services.stock_detail(code, lookback_months, trend_window)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"{code} has no data")
    return detail


@app.get("/api/stocks/{code}/peers")
def get_peers(
    code: str,
    codes: str = Query("", description="comma-separated peer-pool (caller's watchlist)"),
    lookback_months: int = Query(services.DEFAULTS["lookback_months"], ge=1, le=24),
    near_support_pct: float = Query(services.DEFAULTS["near_support_pct"], ge=0.1, le=20.0),
    trend_window: int = Query(services.DEFAULTS["trend_window"], ge=3, le=60),
    bounce_lookback_days: int = Query(services.DEFAULTS["bounce_lookback_days"], ge=1, le=20),
    volume_ma_window: int = Query(services.DEFAULTS["volume_ma_window"], ge=3, le=60),
    revenue_lookback_months: int = Query(services.DEFAULTS["revenue_lookback_months"], ge=1, le=12),
    revenue_yoy_threshold: float = Query(services.DEFAULTS["revenue_yoy_threshold"], ge=-100.0, le=100.0),
) -> dict:
    t = services.Thresholds(
        lookback_months=lookback_months,
        near_support_pct=near_support_pct,
        trend_window=trend_window,
        bounce_lookback_days=bounce_lookback_days,
        volume_ma_window=volume_ma_window,
        revenue_lookback_months=revenue_lookback_months,
        revenue_yoy_threshold=revenue_yoy_threshold,
    )
    result = services.peers(code, t, _split_codes(codes))
    if result is None:
        raise HTTPException(status_code=404, detail=f"{code} has no industry on record")
    return result


@app.get("/api/stocks/{code}/chart")
def get_chart(
    code: str,
    lookback_months: int = Query(services.DEFAULTS["lookback_months"], ge=1, le=24),
    trend_window: int = Query(services.DEFAULTS["trend_window"], ge=3, le=60),
) -> dict:
    chart = services.chart_data(code, lookback_months, trend_window)
    if chart is None:
        raise HTTPException(status_code=404, detail=f"{code} has no price data")
    return chart


@app.get("/api/stocks/{code}/pe-river")
def get_pe_river(
    code: str,
    mode: str = Query("net", regex="^(net|operating|pbr)$"),
    display_months: int = Query(60, ge=12, le=120),
    history_years: int = Query(5, ge=2, le=10),
) -> dict:
    out = services.pe_river(
        code, mode=mode, display_months=display_months, history_years=history_years
    )
    if out is None:
        raise HTTPException(status_code=404, detail=f"{code} 無 per_pbr_daily 資料")
    return out


@app.get("/api/stocks/{code}/news")
def get_stock_news(
    code: str,
    days_back: int = Query(90, ge=7, le=365),
    article_limit: int = Query(30, ge=1, le=100),
) -> dict:
    """個股近期新聞 + LLM 抽取的 forward guidance + change alert（2026-05 起）。

    給 stock detail page「公司近期動向」panel。資料來源 news_articles 表，
    由 etl.update_news 每日跑 cnyes API + Gemini analyzer 維護。
    """
    return services.stock_news_with_guidance(
        code, days_back=days_back, article_limit=article_limit,
    )


@app.get("/api/announcements/{announce_date}/{stock_id}/{serial_number}/mops-url")
def get_announcement_mops_url(announce_date: str, stock_id: str, serial_number: int) -> dict:
    """組 MOPS detail 直接 deep link。

    若 announcements.mops_seq_no + mops_spoke_time 有 cache → 直接組 URL（instant）；
    沒 cache → on-the-fly fetch mopsov listing → 解析 → 寫 DB → 組 URL（~1s 延遲）。
    解不出來回 404。
    """
    out = services.mops_detail_url(announce_date, stock_id, serial_number)
    if out is None:
        raise HTTPException(status_code=404, detail="announcement not found or listing match failed")
    return out


@app.get("/api/peer-arena")
def get_peer_arena(
    tag: str = Query(..., description="Level 2 primary tag, e.g. '半導體_封測'"),
    sort_by: str = Query("bonus_count", description="排序 key"),
    sort_dir: str = Query("desc", regex="^(asc|desc)$"),
    limit: int = Query(50, ge=1, le=200),
) -> dict:
    """同業擂台 — 給定 Level 2 primary tag，回傳該族群所有股票 + 每 metric 在族群內的
    percentile + ★ icon flags（族群動能王 / 毛利率領先 / ROE 領先 / 估值錯置）。
    """
    return services.peer_arena(tag, sort_by=sort_by, sort_dir=sort_dir, limit=limit)


@app.get("/api/stocks/{code}/primary-tag")
def get_stock_primary_tag(code: str) -> dict:
    """輕量查詢：給定 code → 回 primary tag + group + name。
    給 PeerArenaPage 的「打代號 → 跳族群」功能用，避免拉整份 stock_detail。
    """
    from etl.db import connect
    conn = connect()
    try:
        r = conn.execute(
            """SELECT t.tag, v.group_name, u.stock_name
               FROM stock_tags t
               LEFT JOIN tag_vocabulary v ON v.tag = t.tag
               JOIN stock_universe u ON u.stock_id = t.code
               WHERE t.code = ? AND t.is_primary = 1""",
            (code,),
        ).fetchone()
        if not r:
            raise HTTPException(status_code=404, detail=f"{code} has no primary tag")
        return {"code": code, "primary_tag": r[0], "primary_group": r[1], "name": r[2]}
    finally:
        conn.close()


@app.get("/api/stocks/{code}/peer-arena-detail")
def get_stock_peer_arena_detail(code: str) -> dict:
    """個股頁「同業擂台」mini-panel：本檔在自己 tag 內的詳細排名（含 median + 每 metric rank）。"""
    out = services.stock_peer_arena_detail(code)
    if out is None:
        raise HTTPException(status_code=404, detail="stock has no primary tag")
    return out


@app.get("/api/stocks/{code}/dashboard")
def get_stock_dashboard(
    code: str,
    months: int = Query(36, ge=6, le=60),
) -> dict:
    """戰情看板 unified array：每月一 row，含股價/MA + 月營收 + 季財報 + LOCF。
    前端 dumb render 3 個 syncId synced sub-plot + 統一 tooltip。
    """
    return services.stock_dashboard(code, months=months)


@app.get("/api/stocks/{code}/score_history")
def get_stock_score_history(
    code: str,
    days: int = Query(60, ge=7, le=365),
) -> dict:
    """個股近 N 天 4 模式評分歷史快照（給「歷史評分趨勢」panel）。

    背後 = picks_score_history 表，由 etl.snapshot_picks 每天 daily ETL 後跑。
    Scope = watchlist ∪ 4 模式 Top 30 ∪ strong overflow；不在 scope 的個股回空 series。
    """
    return services.picks_score_history(code, days=days)


@app.get("/api/stocks/{code}/announcements")
def get_stock_announcements(
    code: str,
    days_back: int = Query(30, ge=7, le=180),
    limit: int = Query(20, ge=1, le=100),
) -> dict:
    """個股自家近期 MOPS 公告 + LLM 自身 sentiment 判讀（2026-05 起）。

    背後 = announcements WHERE stock_id=code，由 etl.update_announcement_content
    + etl.analyze_announcements 全市場 scope ETL 維護。
    """
    return services.stock_announcements_self(code, days_back=days_back, limit=limit)


@app.get("/api/stocks/{code}/cross_impacts")
def get_stock_cross_impacts(
    code: str,
    days_back: int = Query(30, ge=7, le=180),
    include_low: bool = Query(False, description="True=回傳全部含中性 / 低 confidence 雜訊（debug view）"),
) -> dict:
    """code 被其他公司公告影響的清單（PlanC，2026-05 起）。

    背後 = cross_stock_impacts ← announcements 由 etl.analyze_announcements
    跑 Gemini 抽取。預設只回 direction in 利多/利空 AND confidence='高'。
    """
    return services.cross_stock_impacts_for_affected(
        code, days_back=days_back, high_quality_only=not include_low,
    )


class EtlPayload(BaseModel):
    codes: Optional[List[str]] = None


@app.post("/api/etl/prices")
def post_etl_prices(
    payload: EtlPayload = EtlPayload(),
    backfill: bool = False,
    _: dict = Depends(auth.require_role("admin")),
) -> dict:
    started, msg = jobs.run_prices(backfill=backfill, codes=payload.codes)
    return {"started": started, "message": msg}


@app.post("/api/etl/fundamentals")
def post_etl_fundamentals(
    payload: EtlPayload = EtlPayload(),
    _: dict = Depends(auth.require_role("admin")),
) -> dict:
    started, msg = jobs.run_fundamentals(codes=payload.codes)
    return {"started": started, "message": msg}


@app.post("/api/etl/chips")
def post_etl_chips(
    payload: EtlPayload = EtlPayload(),
    _: dict = Depends(auth.require_role("admin")),
) -> dict:
    started, msg = jobs.run_chips(codes=payload.codes)
    return {"started": started, "message": msg}


@app.post("/api/etl/valuation")
def post_etl_valuation(
    payload: EtlPayload = EtlPayload(),
    _: dict = Depends(auth.require_role("admin")),
) -> dict:
    started, msg = jobs.run_valuation(codes=payload.codes)
    return {"started": started, "message": msg}


@app.post("/api/etl/macro")
def post_etl_macro(_: dict = Depends(auth.require_role("admin"))) -> dict:
    started, msg = jobs.run_macro()
    return {"started": started, "message": msg}


@app.get("/api/macro/snapshot")
def get_macro_snapshot() -> dict:
    """獨立的 macro band data (risk_state + VIX/US10Y/DXY/USDTWD/USDJPY 最新值與
    change/position_12m)。給 /market 等沒 watchlist 的頁面用。"""
    return services.macro_snapshot()


@app.get("/api/macro/market-institutional")
def get_market_institutional(
    lookback_days: int = Query(90, ge=7, le=365),
) -> dict:
    """全市場三大法人每日買賣超時序（元 amount，FinMind 全市場 dataset）。

    跟 futures/sentiment 共享 X 軸；UI 把現股 daily bars + 5d MA 疊在期貨 OI
    chart 下方做視覺 cross-check。

    註：必須定義在 /api/macro/{series} 動態 route 之前，否則會被 {series} 吃掉。
    """
    out = services.market_institutional_series(lookback_days=lookback_days)
    if out is None:
        raise HTTPException(status_code=404, detail="market_institutional_daily empty")
    return out


@app.get("/api/etf/{code}/holdings")
def get_etf_holdings(
    code: str,
    top: int = Query(0, ge=0, le=200),
) -> dict:
    """ETF 最新 PCF 持股明細 + 對前一個 PCF 日的異動（2026-08）。

    純顯示、不影響 scoring。`top=0` 回全部。查無資料 404（該投信的 adapter 還沒做，
    見 etl/etf_adapters/__init__.py 的狀態表）。
    """
    out = services.etf_holdings(code.upper(), top=top)
    if out is None:
        raise HTTPException(status_code=404, detail=f"no PCF data for {code}")
    return out


@app.get("/api/macro/price-volume")
def get_market_price_volume(
    lookback_days: int = Query(120, ge=30, le=365),
) -> dict:
    """大盤價量（加權指數 + 均線乖離 + 成交金額）與市場寬度（2026-11）。

    純顯示、不影響任何 scoring。判讀與實證背景見 services._classify_index_dev60。

    註：必須定義在 /api/macro/{series} 動態 route 之前，否則會被 {series} 吃掉。
    """
    out = services.market_price_volume(lookback_days=lookback_days)
    if out is None:
        raise HTTPException(status_code=404, detail="TWII series empty")
    return out


@app.get("/api/macro/margin")
def get_margin(
    lookback_days: int = Query(120, ge=30, le=365),
) -> dict:
    """全市場融資融券餘額序列 + 判讀（2026-08）。

    純顯示、不影響任何 scoring。判讀門檻與實證背景見 services._classify_margin。

    註：必須定義在 /api/macro/{series} 動態 route 之前，否則會被 {series} 吃掉。
    """
    out = services.margin_overview(lookback_days=lookback_days)
    if out is None:
        raise HTTPException(status_code=404, detail="margin_daily empty")
    return out


@app.get("/api/macro/{series}")
def get_macro(
    series: str,
    lookback_months: int = Query(12, ge=1, le=60),
) -> dict:
    out = services.macro_series(series.upper(), lookback_months)
    if out is None:
        raise HTTPException(status_code=404, detail=f"no data for series {series}")
    return out


@app.get("/api/futures/sentiment")
def get_futures_sentiment(
    lookback_days: int = Query(90, ge=7, le=365),
    contract: str = Query("TX"),
) -> dict:
    """期貨三大法人 sentiment series（Tier 1，2026-05-27 上線）。
    Default: 近 90 天 TX (臺股期貨大型) — foreign/trust/dealer 各自的 net_volume + net_oi。
    """
    out = services.futures_sentiment(lookback_days=lookback_days, contract=contract.upper())
    if out is None:
        raise HTTPException(status_code=404, detail=f"no data for contract {contract}")
    return out


@app.get("/api/etl/status")
def get_etl_status(_: dict = Depends(auth.require_role("admin"))) -> dict:
    return jobs.runner.all_states()


@app.get("/api/etl/runs")
def get_etl_runs(
    limit: int = Query(100, ge=1, le=1000),
    job: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    since: Optional[str] = Query(None, description="ISO date, e.g. 2026-05-01"),
    _: dict = Depends(auth.require_role("admin")),
) -> dict:
    return services.etl_runs(limit=limit, job=job, status=status, since=since)


@app.get("/api/etl/data-freshness")
def get_data_freshness(_: dict = Depends(auth.require_role("admin"))) -> dict:
    return services.data_freshness()


# ─────────────────────────────────────────────────────────────────────
# Admin: 帳號管理（取代 etl/users.py CLI 的 Web UI）
# ─────────────────────────────────────────────────────────────────────
class _UserCreateBody(BaseModel):
    username: str
    password: str
    role: str  # 'friend' | 'admin'


class _UserPasswordBody(BaseModel):
    password: str


class _UserRoleBody(BaseModel):
    role: str  # 'friend' | 'admin'


def _validate_role(role: str) -> str:
    if role not in ("friend", "admin", "family"):
        raise HTTPException(status_code=400, detail="role 必須是 friend / admin / family")
    return role


def _validate_password(pw: str) -> str:
    if len(pw) < 8:
        raise HTTPException(status_code=400, detail="密碼至少 8 字")
    return pw


@app.get("/api/admin/users")
def list_users(_user: dict = Depends(auth.require_role("admin"))) -> dict:
    from etl.db import connect
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT user_id, username, role, created_at, last_login_at "
            "FROM users ORDER BY user_id"
        ).fetchall()
        return {
            "rows": [
                {
                    "user_id": r[0],
                    "username": r[1],
                    "role": r[2],
                    "created_at": r[3],
                    "last_login_at": r[4],
                }
                for r in rows
            ]
        }
    finally:
        conn.close()


@app.post("/api/admin/users")
def create_user(
    body: _UserCreateBody,
    _user: dict = Depends(auth.require_role("admin")),
) -> dict:
    from datetime import datetime
    import bcrypt
    from etl.db import connect

    _validate_role(body.role)
    _validate_password(body.password)
    if not body.username.strip():
        raise HTTPException(status_code=400, detail="username 不能空白")

    conn = connect()
    try:
        existing = conn.execute(
            "SELECT user_id FROM users WHERE username = ?", (body.username,)
        ).fetchone()
        if existing:
            raise HTTPException(status_code=409, detail=f"帳號 {body.username!r} 已存在")
        pw_hash = bcrypt.hashpw(body.password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
        conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at) VALUES (?, ?, ?, ?)",
            (body.username, pw_hash, body.role, datetime.now().isoformat(timespec="seconds")),
        )
        conn.commit()
        return {"ok": True, "username": body.username, "role": body.role}
    finally:
        conn.close()


@app.patch("/api/admin/users/{username}/password")
def set_user_password(
    username: str,
    body: _UserPasswordBody,
    _user: dict = Depends(auth.require_role("admin")),
) -> dict:
    import bcrypt
    from etl.db import connect

    _validate_password(body.password)
    conn = connect()
    try:
        row = conn.execute(
            "SELECT user_id FROM users WHERE username = ?", (username,)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"找不到帳號 {username!r}")
        pw_hash = bcrypt.hashpw(body.password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE username = ?",
            (pw_hash, username),
        )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


@app.patch("/api/admin/users/{username}/role")
def set_user_role(
    username: str,
    body: _UserRoleBody,
    user: dict = Depends(auth.require_role("admin")),
) -> dict:
    _validate_role(body.role)
    # 禁止自降權（admin 把自己降成 friend → 立刻失去管理權，無法回頭）
    if username == user.get("u") and body.role != "admin":
        raise HTTPException(status_code=400, detail="不能把自己降權；如需切換請另開帳號")

    from etl.db import connect
    conn = connect()
    try:
        row = conn.execute(
            "SELECT user_id, role FROM users WHERE username = ?", (username,)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"找不到帳號 {username!r}")
        # 禁止把最後一個 admin 降成 friend（系統會沒有 admin）
        if row[1] == "admin" and body.role != "admin":
            admin_count = conn.execute(
                "SELECT COUNT(*) FROM users WHERE role = 'admin'"
            ).fetchone()[0]
            if admin_count <= 1:
                raise HTTPException(
                    status_code=400, detail="不能降權最後一個 admin（系統會沒有任何管理員）"
                )
        conn.execute("UPDATE users SET role = ? WHERE username = ?", (body.role, username))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


@app.delete("/api/admin/users/{username}")
def delete_user(
    username: str,
    user: dict = Depends(auth.require_role("admin")),
) -> dict:
    # 禁止刪除自己（會立刻失去管理權）
    if username == user.get("u"):
        raise HTTPException(status_code=400, detail="不能刪除自己")
    from etl.db import connect
    conn = connect()
    try:
        row = conn.execute(
            "SELECT user_id, role FROM users WHERE username = ?", (username,)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"找不到帳號 {username!r}")
        # 禁止刪除最後一個 admin
        if row[1] == "admin":
            admin_count = conn.execute(
                "SELECT COUNT(*) FROM users WHERE role = 'admin'"
            ).fetchone()[0]
            if admin_count <= 1:
                raise HTTPException(
                    status_code=400, detail="不能刪除最後一個 admin"
                )
        conn.execute("DELETE FROM users WHERE username = ?", (username,))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


@app.get("/api/universe")
def get_universe() -> dict:
    return services.universe()


@app.get("/api/market")
def get_market(
    min_cap_yi: float = Query(100, ge=0, le=100000),
    market: Optional[str] = Query(None),
    industry: Optional[str] = Query(None),
    tag: Optional[str] = Query(None, description="filter by stock_tags primary Level 2"),
    tag_group: Optional[str] = Query(None, description="filter by Level 1 group_name (大類)"),
    tag_l3: Optional[str] = Query(None, description="filter by Level 3 concept tag (橫切)"),
) -> dict:
    if market not in (None, "twse", "tpex"):
        raise HTTPException(status_code=400, detail="market must be 'twse' or 'tpex'")
    return services.market_scan(
        min_cap_yi=min_cap_yi, market=market, industry=industry,
        tag=tag, tag_group=tag_group, tag_l3=tag_l3,
    )


@app.get("/api/tags/list")
def get_tags_list() -> dict:
    """tag vocabulary（Level 2 + Level 3）給前端 filter 用。"""
    return services.list_tag_vocabulary()


# ─────────────────────────────────────────────────────────────────────
# Admin: tag 人工審核（Stage B）—— gemini 低信心打標的人工 override
# ─────────────────────────────────────────────────────────────────────
class _TagOverrideBody(BaseModel):
    primary: str
    level3: List[str] = []


@app.get("/api/admin/tags/review")
def list_tag_review(
    limit: int = Query(200, ge=1, le=2000),
    _user: dict = Depends(auth.require_role("admin")),
) -> dict:
    """待人工審核清單：gemini 標 notes='manual_review_needed'（confidence < 0.5）
    且尚無 manual override 的股票，按市值排序（重要的先審）。

    回傳每檔的現 primary（tag + group + confidence）+ 現 level3，給前端預填編輯器。
    `total` 是全部待審數（不受 limit 限制）。
    """
    from etl.db import connect

    conn = connect()
    try:
        no_override = (
            "NOT EXISTS (SELECT 1 FROM stock_tags m WHERE m.code = t.code "
            "AND m.source = 'manual' AND m.is_primary = 1)"
        )
        # 只審普通股。2026-09 修 universe classifier 前，36 檔存託憑證 + 34 檔權證
        # 被歸成 category='common'、跟著被 LLM 打標，於是「聯環(中國藥廠 DR)=證券」
        # 這種列塞滿待審清單（308 筆裡有 71 筆根本不是股票）。classifier 已修，
        # 這裡再加一道，免得未來有新的非普通股漏網又灌進來。
        is_common = (
            "EXISTS (SELECT 1 FROM stock_universe c WHERE c.stock_id = t.code "
            "AND c.category = 'common')"
        )
        total = conn.execute(
            f"""SELECT COUNT(*) FROM stock_tags t
                WHERE t.source = 'gemini' AND t.is_primary = 1
                  AND t.notes = 'manual_review_needed'
                  AND {no_override} AND {is_common}"""
        ).fetchone()[0]

        rows = conn.execute(
            f"""
            SELECT t.code,
                   COALESCE(u.stock_name, i.name) AS name,
                   t.tag        AS primary_tag,
                   v.group_name AS primary_group,
                   t.confidence,
                   t.vocab_version,
                   i.industry,
                   (SELECT mc.market_cap FROM market_cap_snapshot mc
                     WHERE mc.stock_id = t.code
                     ORDER BY mc.snapshot_date DESC LIMIT 1) AS market_cap
            FROM stock_tags t
            LEFT JOIN stock_universe u ON u.stock_id = t.code
            LEFT JOIN stock_info i     ON i.code = t.code
            LEFT JOIN tag_vocabulary v ON v.tag = t.tag
            WHERE t.source = 'gemini' AND t.is_primary = 1
              AND t.notes = 'manual_review_needed'
              AND {no_override} AND {is_common}
            ORDER BY (market_cap IS NULL), market_cap DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

        codes = [r[0] for r in rows]
        # bulk 撈這些 code 的 gemini level3（is_primary=0）預填編輯器
        level3_by_code: dict[str, list[str]] = {c: [] for c in codes}
        if codes:
            placeholders = ",".join("?" * len(codes))
            for c, tag in conn.execute(
                f"""SELECT code, tag FROM stock_tags
                    WHERE source = 'gemini' AND is_primary = 0
                      AND code IN ({placeholders})""",
                codes,
            ).fetchall():
                level3_by_code.setdefault(c, []).append(tag)

        items = [
            {
                "code": r[0],
                "name": r[1],
                "primary_tag": r[2],
                "primary_group": r[3],
                "confidence": r[4],
                "vocab_version": r[5],
                "industry": r[6],
                "market_cap_yi": (r[7] / 100_000_000) if r[7] else None,
                "level3": level3_by_code.get(r[0], []),
            }
            for r in rows
        ]
        return {"total": total, "returned": len(items), "items": items}
    finally:
        conn.close()


@app.post("/api/admin/tags/{code}")
def save_tag_override(
    code: str,
    body: _TagOverrideBody,
    _user: dict = Depends(auth.require_role("admin")),
) -> dict:
    """人工 override 一檔 tag（source='manual'，最高優先）。先驗證 tag 合法。"""
    from etl.db import connect, save_manual_tags

    conn = connect()
    try:
        l2 = {r[0] for r in conn.execute(
            "SELECT tag FROM tag_vocabulary WHERE level = 2"
        ).fetchall()}
        l3 = {r[0] for r in conn.execute(
            "SELECT tag FROM tag_vocabulary WHERE level = 3"
        ).fetchall()}
        if body.primary not in l2:
            raise HTTPException(
                status_code=400, detail=f"primary {body.primary!r} 不是合法 Level 2 tag"
            )
        bad = [t for t in body.level3 if t not in l3]
        if bad:
            raise HTTPException(status_code=400, detail=f"非法 Level 3 tag: {bad}")
        n = save_manual_tags(conn, code, body.primary, body.level3)
        return {"ok": True, "code": code, "rows_written": n}
    finally:
        conn.close()


# ── Stage C: tag drift 提案（LLM 建議改分類 → 人工核准 / 駁回）────────────
@app.get("/api/admin/tags/proposals")
def list_tag_proposals(_user: dict = Depends(auth.require_role("admin"))) -> dict:
    """pending 的改分類提案（detect_tag_drift 寫入），按市值排序。
    注意：此 route 必須在 GET /api/admin/tags/{code} 之前宣告。"""
    from etl.db import connect

    conn = connect()
    try:
        rows = conn.execute(
            """
            SELECT p.code,
                   COALESCE(u.stock_name, i.name) AS name,
                   p.current_tag, vc.group_name AS current_group,
                   p.suggested_tag, vs.group_name AS suggested_group,
                   p.confidence, p.reason, p.detected_at,
                   (SELECT mc.market_cap FROM market_cap_snapshot mc
                     WHERE mc.stock_id = p.code
                     ORDER BY mc.snapshot_date DESC LIMIT 1) AS market_cap
            FROM tag_change_proposals p
            LEFT JOIN stock_universe u  ON u.stock_id = p.code
            LEFT JOIN stock_info i      ON i.code = p.code
            LEFT JOIN tag_vocabulary vc ON vc.tag = p.current_tag
            LEFT JOIN tag_vocabulary vs ON vs.tag = p.suggested_tag
            WHERE p.status = 'pending'
            ORDER BY (market_cap IS NULL), market_cap DESC
            """
        ).fetchall()
        items = [
            {
                "code": r[0],
                "name": r[1],
                "current_tag": r[2],
                "current_group": r[3],
                "suggested_tag": r[4],
                "suggested_group": r[5],
                "confidence": r[6],
                "reason": r[7],
                "detected_at": r[8],
                "market_cap_yi": (r[9] / 100_000_000) if r[9] else None,
            }
            for r in rows
        ]
        return {"count": len(items), "items": items}
    finally:
        conn.close()


@app.post("/api/admin/tags/proposals/{code}/apply")
def apply_tag_proposal(
    code: str,
    _user: dict = Depends(auth.require_role("admin")),
) -> dict:
    """採納提案：把 suggested_tag 套成 manual primary（保留現有 level3），
    提案標 applied。套成 manual 後此檔脫離 gemini 重標 / drift 偵測 scope。"""
    from datetime import datetime
    from etl.db import connect, save_manual_tags

    conn = connect()
    try:
        p = conn.execute(
            "SELECT suggested_tag FROM tag_change_proposals WHERE code = ? AND status = 'pending'",
            (code,),
        ).fetchone()
        if not p:
            raise HTTPException(status_code=404, detail=f"{code} 無 pending 提案")
        suggested = p[0]
        # 驗證 suggested_tag 仍是合法 Level 2 vocabulary（提案產生後 vocabulary 可能 bump
        # 移除/改名該 tag；DB FK 因未開 PRAGMA foreign_keys 而失效，必須 app 層驗）。
        valid = conn.execute(
            "SELECT 1 FROM tag_vocabulary WHERE tag = ? AND level = 2", (suggested,)
        ).fetchone()
        if not valid:
            raise HTTPException(
                status_code=409,
                detail=f"建議的 tag {suggested!r} 已不在現行 vocabulary（請駁回此提案）",
            )
        save_manual_tags(conn, code, suggested, [])  # level3 保留現有 gemini
        conn.execute(
            "UPDATE tag_change_proposals SET status = 'applied', resolved_at = ? WHERE code = ?",
            (datetime.now().isoformat(timespec="seconds"), code),
        )
        conn.commit()
        return {"ok": True, "code": code, "applied_primary": suggested}
    finally:
        conn.close()


@app.post("/api/admin/tags/proposals/{code}/dismiss")
def dismiss_tag_proposal(
    code: str,
    _user: dict = Depends(auth.require_role("admin")),
) -> dict:
    """駁回提案：保留現分類，標 dismissed（同建議不會被重偵測復活）。"""
    from datetime import datetime
    from etl.db import connect

    conn = connect()
    try:
        cur = conn.execute(
            "UPDATE tag_change_proposals SET status = 'dismissed', resolved_at = ? "
            "WHERE code = ? AND status = 'pending'",
            (datetime.now().isoformat(timespec="seconds"), code),
        )
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail=f"{code} 無 pending 提案")
        return {"ok": True, "code": code}
    finally:
        conn.close()


@app.get("/api/admin/tags/{code}")
def get_tag_for_override(
    code: str,
    _user: dict = Depends(auth.require_role("admin")),
) -> dict:
    """任一股票的現有 tag 狀態（不限信心 / 來源），給「搜代號 → 直接 override」用。
    回傳 shape 對齊 review item（多帶 source），primary 可為 null（尚未分類）。
    注意：此 route 必須宣告在 GET /api/admin/tags/review 之後，否則 'review'
    會被當成 {code} 吃掉。
    """
    from etl.db import connect

    conn = connect()
    try:
        name_row = conn.execute(
            "SELECT stock_name FROM stock_universe WHERE stock_id = ?", (code,)
        ).fetchone()
        info_row = conn.execute(
            "SELECT name, industry FROM stock_info WHERE code = ?", (code,)
        ).fetchone()
        if not name_row and not info_row:
            raise HTTPException(
                status_code=404, detail=f"{code} 不在 stock_universe / stock_info"
            )
        name = (name_row[0] if name_row else None) or (info_row[0] if info_row else None)
        industry = info_row[1] if info_row else None

        mc = conn.execute(
            "SELECT market_cap FROM market_cap_snapshot WHERE stock_id = ? "
            "ORDER BY snapshot_date DESC LIMIT 1",
            (code,),
        ).fetchone()
        market_cap_yi = (mc[0] / 100_000_000) if (mc and mc[0]) else None

        prim = conn.execute(
            """SELECT t.tag, v.group_name, t.confidence, t.source, t.vocab_version
               FROM stock_tags t LEFT JOIN tag_vocabulary v ON v.tag = t.tag
               WHERE t.code = ? AND t.is_primary = 1""",
            (code,),
        ).fetchone()
        level3 = [
            r[0] for r in conn.execute(
                "SELECT tag FROM stock_tags WHERE code = ? AND is_primary = 0", (code,)
            ).fetchall()
        ]
        return {
            "code": code,
            "name": name,
            "primary_tag": prim[0] if prim else None,
            "primary_group": prim[1] if prim else None,
            "confidence": prim[2] if prim else None,
            "source": prim[3] if prim else None,
            "vocab_version": prim[4] if prim else None,
            "industry": industry,
            "market_cap_yi": market_cap_yi,
            "level3": level3,
        }
    finally:
        conn.close()


@app.get("/api/news")
def get_news(
    date: Optional[str] = Query(None),
    min_cap_yi: float = Query(100, ge=0, le=100000),
    code: Optional[str] = Query(None),
    industry: Optional[str] = Query(None),
) -> dict:
    return services.news_feed(
        date_str=date, min_cap_yi=min_cap_yi, code=code, industry=industry,
    )


# Serve built frontend if it exists (production single-server mode)
_web_dist = Path(__file__).resolve().parent.parent / "web" / "dist"
if _web_dist.exists():
    app.mount("/assets", StaticFiles(directory=_web_dist / "assets"), name="assets")

    @app.get("/{full_path:path}")
    def spa_fallback(full_path: str):
        # API routes are matched above; anything else falls through to index.html
        # so client-side routes like /stock/2330 work on refresh.
        candidate = _web_dist / full_path
        if full_path and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(_web_dist / "index.html")
