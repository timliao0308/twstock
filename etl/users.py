"""使用者帳號管理 CLI（2026-05-16 引入，配合自架 auth 取代 CF Access）。

Usage:
    python -m etl.users add <username> <role>           # 互動 prompt 密碼，role = friend|admin|family
    python -m etl.users list                             # 列出所有帳號（含 portfolio_owner）
    python -m etl.users set-password <username>          # 改密碼
    python -m etl.users set-owner <username> <owner>     # 綁持股 owner：self|spouse|none
    python -m etl.users delete <username>                # 刪除帳號

Bcrypt 雜湊存 password_hash，role 限 friend|admin|family（CHECK constraint 在 db.py schema）。
portfolio_owner 把帳號對到 portfolio_holdings.owner（self=本人 / spouse=配偶），關注清單
「持有」分組就依實際持股自動判定，不用手動標。none = 解除綁定。
"""
from __future__ import annotations

import getpass
import sys
from datetime import datetime
from pathlib import Path

import bcrypt

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from etl.db import connect

VALID_ROLES = {"friend", "admin", "family"}
VALID_OWNERS = {"self", "spouse"}


def _hash_password(plaintext: str) -> str:
    return bcrypt.hashpw(plaintext.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plaintext: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(plaintext.encode("utf-8"), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def _prompt_password(confirm: bool = True) -> str:
    pw = getpass.getpass("密碼：")
    if len(pw) < 8:
        print("✗ 密碼太短（< 8 字），重來。", file=sys.stderr)
        sys.exit(2)
    if confirm:
        pw2 = getpass.getpass("再輸一次：")
        if pw != pw2:
            print("✗ 兩次密碼不一致。", file=sys.stderr)
            sys.exit(2)
    return pw


def cmd_add(username: str, role: str) -> int:
    if role not in VALID_ROLES:
        print(f"✗ role 必須是 friend / admin / family，給了 {role!r}", file=sys.stderr)
        return 2
    conn = connect()
    try:
        existing = conn.execute(
            "SELECT user_id FROM users WHERE username = ?", (username,)
        ).fetchone()
        if existing:
            print(f"✗ 使用者 {username!r} 已存在", file=sys.stderr)
            return 1
        pw = _prompt_password()
        conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at) "
            "VALUES (?, ?, ?, ?)",
            (username, _hash_password(pw), role, datetime.now().isoformat(timespec="seconds")),
        )
        conn.commit()
        print(f"✓ 已建立 {username} (role={role})")
        return 0
    finally:
        conn.close()


def cmd_list() -> int:
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT user_id, username, role, portfolio_owner, created_at, last_login_at "
            "FROM users ORDER BY user_id"
        ).fetchall()
        if not rows:
            print("（沒有任何使用者，跑 `python -m etl.users add <name> admin` 建第一個 admin）")
            return 0
        print(f"{'ID':<4} {'Username':<20} {'Role':<8} {'Owner':<8} {'Created':<20} {'Last login'}")
        print("-" * 84)
        for uid, uname, role, owner, created, last in rows:
            print(f"{uid:<4} {uname:<20} {role:<8} {owner or '—':<8} {created:<20} {last or '—'}")
        return 0
    finally:
        conn.close()


def cmd_set_password(username: str) -> int:
    conn = connect()
    try:
        row = conn.execute(
            "SELECT user_id FROM users WHERE username = ?", (username,)
        ).fetchone()
        if not row:
            print(f"✗ 找不到使用者 {username!r}", file=sys.stderr)
            return 1
        pw = _prompt_password()
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE username = ?",
            (_hash_password(pw), username),
        )
        conn.commit()
        print(f"✓ {username} 密碼已更新")
        return 0
    finally:
        conn.close()


def cmd_set_owner(username: str, owner: str) -> int:
    owner_norm: str | None
    if owner.lower() in ("none", "null", "-", ""):
        owner_norm = None
    elif owner in VALID_OWNERS:
        owner_norm = owner
    else:
        print(f"✗ owner 必須是 self / spouse / none，給了 {owner!r}", file=sys.stderr)
        return 2
    from etl.db import set_user_portfolio_owner

    if not set_user_portfolio_owner(username, owner_norm):
        print(f"✗ 找不到使用者 {username!r}", file=sys.stderr)
        return 1
    print(f"✓ {username} portfolio_owner = {owner_norm or '（已解除）'}")
    return 0


def cmd_delete(username: str) -> int:
    conn = connect()
    try:
        row = conn.execute(
            "SELECT user_id FROM users WHERE username = ?", (username,)
        ).fetchone()
        if not row:
            print(f"✗ 找不到使用者 {username!r}", file=sys.stderr)
            return 1
        confirm = input(f"確認刪除 {username}？(yes/no)：")
        if confirm.strip().lower() != "yes":
            print("取消。")
            return 0
        conn.execute("DELETE FROM users WHERE username = ?", (username,))
        conn.commit()
        print(f"✓ 已刪除 {username}")
        return 0
    finally:
        conn.close()


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 0
    cmd = argv[1]
    if cmd == "add":
        if len(argv) != 4:
            print("Usage: python -m etl.users add <username> <role>", file=sys.stderr)
            return 2
        return cmd_add(argv[2], argv[3])
    if cmd == "list":
        return cmd_list()
    if cmd == "set-password":
        if len(argv) != 3:
            print("Usage: python -m etl.users set-password <username>", file=sys.stderr)
            return 2
        return cmd_set_password(argv[2])
    if cmd == "set-owner":
        if len(argv) != 4:
            print("Usage: python -m etl.users set-owner <username> <self|spouse|none>", file=sys.stderr)
            return 2
        return cmd_set_owner(argv[2], argv[3])
    if cmd == "delete":
        if len(argv) != 3:
            print("Usage: python -m etl.users delete <username>", file=sys.stderr)
            return 2
        return cmd_delete(argv[2])
    print(f"unknown command: {cmd}", file=sys.stderr)
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
