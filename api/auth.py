"""自架 cookie-based auth（2026-05-16 引入，取代 CF Access）。

設計：
- Cookie：itsdangerous URLSafeTimedSerializer 簽名的 stateless token
  payload = {"uid": user_id, "role": "friend"|"admin", "u": username}
  有效期 SESSION_DAYS（預設 90 天），由 itsdangerous loads(max_age=...) 驗證
- 安全 flags：HttpOnly、Secure、SameSite=Strict
  - SameSite=Strict 對「子網域之間（twstock.tcoredata.com → api-twstock.tcoredata.com）」
    仍是 same-site（registrable domain = tcoredata.com），所以 frontend
    fetch 帶 credentials='include' 還是會送 cookie，不影響功能
  - 防 cross-site CSRF（第三方網站不能誘發瀏覽器送這個 cookie）
- 密碼：bcrypt（etl/users.py 同 lib）

環境變數：
- SITE_AUTH_SECRET：cookie 簽名金鑰（**必設**），建議 ≥ 32 bytes hex
- SITE_AUTH_DEV_BYPASS：dev mode 跳過 auth（dev 跑 vite proxy 時方便），
  設為 "1" 啟用；prod 必須不設或設為其他值
"""
from __future__ import annotations

import os
import secrets
from datetime import datetime
from typing import Any, Optional

from fastapi import Cookie, Depends, HTTPException, Response, status
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from etl.db import connect

COOKIE_NAME = "twstock_auth"
SESSION_DAYS = 90

_SECRET = os.environ.get("SITE_AUTH_SECRET")
DEV_BYPASS = os.environ.get("SITE_AUTH_DEV_BYPASS") == "1"
# Cookie Secure flag — prod 預設 True（必須 HTTPS）；
# dev 在 localhost HTTP 上跑時要設 SITE_AUTH_INSECURE_COOKIE=1 才能成功 set-cookie。
SECURE_COOKIE = os.environ.get("SITE_AUTH_INSECURE_COOKIE") != "1"

if not _SECRET and not DEV_BYPASS:
    # Fail fast — 一旦 prod 部署忘了設 SITE_AUTH_SECRET 會炸，免得無聲簽
    # 一組可預測 token 讓人偽造。dev 時 DEV_BYPASS=1 不必設這個。
    raise RuntimeError(
        "SITE_AUTH_SECRET 環境變數沒設（cookie 簽名金鑰）。"
        "prod 請在 ~/.zshenv 加，dev 用 SITE_AUTH_DEV_BYPASS=1 跳過 auth。"
    )

_serializer: URLSafeTimedSerializer | None = (
    URLSafeTimedSerializer(_SECRET, salt="twstock-auth-cookie") if _SECRET else None
)


# ─────────────────────────────────────────────────────────────────────
# 密碼雜湊（複用 etl/users.py 的邏輯，避免 import bcrypt 兩次）
# ─────────────────────────────────────────────────────────────────────
def verify_password(plaintext: str, hashed: str) -> bool:
    import bcrypt
    try:
        return bcrypt.checkpw(plaintext.encode("utf-8"), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


# ─────────────────────────────────────────────────────────────────────
# Cookie 簽 / 驗
# ─────────────────────────────────────────────────────────────────────
def issue_cookie(response: Response, *, user_id: int, username: str, role: str) -> None:
    assert _serializer is not None
    payload = {"uid": user_id, "u": username, "role": role}
    token = _serializer.dumps(payload)
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=SESSION_DAYS * 86400,
        httponly=True,
        secure=SECURE_COOKIE,
        samesite="strict",
        path="/",
    )


def clear_cookie(response: Response) -> None:
    response.delete_cookie(
        key=COOKIE_NAME,
        path="/",
        samesite="strict",
        secure=SECURE_COOKIE,
    )


def _decode_cookie(token: str | None) -> Optional[dict]:
    if not token or _serializer is None:
        return None
    try:
        return _serializer.loads(token, max_age=SESSION_DAYS * 86400)
    except (BadSignature, SignatureExpired):
        return None


# ─────────────────────────────────────────────────────────────────────
# DB 操作
# ─────────────────────────────────────────────────────────────────────
def authenticate(username: str, password: str) -> Optional[dict]:
    """成功回 {"user_id", "username", "role"}；失敗回 None。"""
    conn = connect()
    try:
        row = conn.execute(
            "SELECT user_id, username, password_hash, role FROM users WHERE username = ?",
            (username,),
        ).fetchone()
        if not row:
            return None
        user_id, uname, pw_hash, role = row
        if not verify_password(password, pw_hash):
            return None
        # 更新 last_login_at
        conn.execute(
            "UPDATE users SET last_login_at = ? WHERE user_id = ?",
            (datetime.now().isoformat(timespec="seconds"), user_id),
        )
        conn.commit()
        return {"user_id": user_id, "username": uname, "role": role}
    finally:
        conn.close()


# ─────────────────────────────────────────────────────────────────────
# FastAPI Depends — current_user / require_role
# ─────────────────────────────────────────────────────────────────────
def current_user(
    token: Optional[str] = Cookie(None, alias=COOKIE_NAME),
) -> Optional[dict]:
    """回 {"uid", "u", "role"} 或 None（未登入 / cookie 失效）。
    dev bypass 時回一個假 admin user。"""
    if DEV_BYPASS:
        return {"uid": 0, "u": "dev", "role": "admin"}
    return _decode_cookie(token)


def require_role(min_role: str):
    """FastAPI Depends factory。給 endpoint 加 `_user=Depends(require_role("friend"))`。
    friend < admin（admin 也通過 friend 檢查）。401 = 沒登入，403 = role 不夠。
    註：role 'family'（家庭成員）不在 friend 階層內 —— 它是給特定頁面用的
    旁支角色（見 require_any_role），不會自動通過 friend/admin 頁。
    """
    if min_role not in ("friend", "admin"):
        raise ValueError(f"unknown role: {min_role}")

    def dep(user: Optional[dict] = Depends(current_user)) -> dict[str, Any]:
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="未登入",
            )
        if min_role == "admin" and user.get("role") != "admin":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="需要 admin 權限",
            )
        # min_role == "friend"：friend / admin 通；family 不通（旁支角色，限定頁面才放行）
        if min_role == "friend" and user.get("role") not in ("friend", "admin"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="需要 friend 權限",
            )
        return user

    return dep


def require_any_role(allowed: set[str]):
    """FastAPI Depends factory：role 必須在 `allowed` 集合內（精確比對，非階層）。
    給「只有特定幾種角色能看」的頁面用，例如家庭持股頁 = {'admin', 'family'}。
    401 = 沒登入，403 = role 不在集合。"""

    def dep(user: Optional[dict] = Depends(current_user)) -> dict[str, Any]:
        if user is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="未登入")
        if user.get("role") not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"需要下列角色之一：{sorted(allowed)}",
            )
        return user

    return dep


def gen_secret() -> str:
    """產生新的 cookie 簽名金鑰建議值（32 bytes hex）。CLI 用。"""
    return secrets.token_hex(32)


if __name__ == "__main__":
    # 跑 `python -m api.auth` 印一個隨機 secret，方便初始化環境變數
    print(gen_secret())
