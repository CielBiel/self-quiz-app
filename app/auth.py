# -*- coding: utf-8 -*-
"""
鉴权模块：多用户账号体系。
- 每个账号在 users 表独立存放，密码用 PBKDF2 哈希，不明文保存。
- 登录成功后颁发带用户 id 的签名 token，后续请求在 Header 中携带校验。
- role 取 admin（管理员，可管理账号）/ user（普通用户）。
"""
import hashlib
import hmac
import base64
import json
import secrets

from fastapi import Header, HTTPException

from .database import get_conn

# 签名用的本机密钥（首次运行自动生成并写入数据库，避免硬编码）
SETTING_KEY_SECRET = "secret"
DEFAULT_ADMIN_USERNAME = "admin"   # 初始管理员账号名
DEFAULT_PASSWORD = "admin123"      # 初始默认密码，登录后建议在设置里修改

# 三级角色：super 总管理员 / sub 子管理员 / user 普通用户
ROLE_SUPER = "super"   # 总管理员：唯一，可提拔子管理员、配置 AI、管理账号与资料审批
ROLE_SUB = "sub"       # 子管理员：可审批注册、审批资料申请、删普通用户；不可改 AI、不可提拔他人
ROLE_USER = "user"     # 普通用户
MANAGER_ROLES = (ROLE_SUPER, ROLE_SUB)   # 具备管理权限的角色
VALID_ROLES = (ROLE_SUPER, ROLE_SUB, ROLE_USER)


def is_manager(role: str) -> bool:
    """是否为管理员（总管理员或子管理员）。"""
    return role in MANAGER_ROLES


def _get_secret() -> str:
    """读取/自动生成接口签名密钥。"""
    conn = get_conn()
    row = conn.execute("SELECT value FROM settings WHERE key=? AND owner_id IS NULL", (SETTING_KEY_SECRET,)).fetchone()
    if row:
        return row["value"]
    secret = secrets.token_hex(16)
    conn.execute("INSERT INTO settings(owner_id, key, value) VALUES(NULL, ?, ?)", (SETTING_KEY_SECRET, secret))
    conn.commit()
    conn.close()
    return secret


def hash_password(password: str) -> str:
    """把密码哈希成 salt:hash 形式存储。"""
    salt = secrets.token_hex(8)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000)
    return f"{salt}:{digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """校验输入密码是否与存储哈希一致。"""
    try:
        salt, digest = stored.split(":")
        check = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000)
        return hmac.compare_digest(check.hex(), digest)
    except Exception:
        return False


def _row_to_user(r) -> dict:
    return {
        "id": r["id"],
        "username": r["username"],
        "role": r["role"],
        "status": r["status"],
        "nickname": r["nickname"] if "nickname" in r.keys() else "",
        "avatar": r["avatar"] if "avatar" in r.keys() else "",
        "created_at": r["created_at"],
    }


def get_user(uid: int) -> dict | None:
    """按 id 查询账号，返回脱敏字典；不存在返回 None。"""
    conn = get_conn()
    r = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    conn.close()
    return _row_to_user(r) if r else None


def verify_login(username: str, password: str) -> dict | None:
    """校验用户名+密码，成功返回账号字典（含 status），失败返回 None。"""
    conn = get_conn()
    r = conn.execute("SELECT * FROM users WHERE username=?", (username.strip(),)).fetchone()
    conn.close()
    if not r or not verify_password(password, r["password_hash"]):
        return None
    return _row_to_user(r)


def list_users() -> list[dict]:
    """列出全部账号（管理员用），附带名下题库数量 deck_count。"""
    conn = get_conn()
    rows = conn.execute("SELECT * FROM users ORDER BY id").fetchall()
    result = []
    for r in rows:
        u = _row_to_user(r)
        u["deck_count"] = conn.execute(
            "SELECT COUNT(*) AS c FROM decks WHERE owner_id=? AND deleted_at IS NULL", (r["id"],)
        ).fetchone()["c"]
        result.append(u)
    conn.close()
    return result


def list_pending_users() -> list[dict]:
    """列出待审核（status=pending）的账号（管理员审批用）。"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM users WHERE status='pending' ORDER BY id").fetchall()
    conn.close()
    return [_row_to_user(r) for r in rows]


def create_user(username: str, password: str, role: str = "user", status: str = "pending") -> int:
    """新增账号，返回新账号 id；重名或参数不合法时抛 ValueError。

    status 默认 pending（自助注册待审核）；管理员后台建号可传 active。
    """
    username = (username or "").strip()
    if not username or len(password) < 6:
        raise ValueError("用户名不能为空，密码不少于 6 位")
    if role not in VALID_ROLES:
        role = ROLE_USER
    if status not in ("pending", "active"):
        status = "pending"
    conn = get_conn()
    exists = conn.execute("SELECT id FROM users WHERE username=? OR nickname=?", (username, username)).fetchone()
    if exists:
        conn.close()
        raise ValueError("该名字已存在")
    cur = conn.execute(
        "INSERT INTO users(username, nickname, password_hash, role, status) VALUES(?, ?, ?, ?, ?)",
        (username, username, hash_password(password), role, status),
    )
    conn.commit()
    uid = cur.lastrowid
    conn.close()
    return uid


def approve_user(uid: int) -> None:
    """通过审核：把账号状态置为 active；账号不存在抛 ValueError。"""
    conn = get_conn()
    r = conn.execute("SELECT id FROM users WHERE id=?", (uid,)).fetchone()
    if not r:
        conn.close()
        raise ValueError("账号不存在")
    conn.execute("UPDATE users SET status='active' WHERE id=?", (uid,))
    conn.commit()
    conn.close()


def delete_user(uid: int) -> None:
    """删除账号；其下题库、题目、记录由外键级联清除。账号不存在抛 ValueError。"""
    conn = get_conn()
    r = conn.execute("SELECT id FROM users WHERE id=?", (uid,)).fetchone()
    if not r:
        conn.close()
        raise ValueError("账号不存在")
    conn.execute("DELETE FROM users WHERE id=?", (uid,))
    conn.commit()
    conn.close()


def change_password(uid: int, old_password: str, new_password: str) -> None:
    """校验旧密码后更新为新密码；不满足条件抛 ValueError，由接口层转成 400。"""
    old_password = old_password or ""
    new_password = (new_password or "").strip()
    if not old_password:
        raise ValueError("旧密码不能为空")
    if not new_password:
        raise ValueError("新密码不能为空")
    if len(new_password) < 6:
        raise ValueError("新密码长度不能少于 6 位")
    conn = get_conn()
    r = conn.execute("SELECT password_hash FROM users WHERE id=?", (uid,)).fetchone()
    if not r or not verify_password(old_password, r["password_hash"]):
        conn.close()
        raise ValueError("旧密码错误")
    if new_password == old_password.strip():
        conn.close()
        raise ValueError("新密码不能与旧密码相同")
    conn.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(new_password), uid))
    conn.commit()
    conn.close()


def set_password(uid: int, new_password: str) -> None:
    """管理员后台重置某账号密码：只更新 password_hash，头像/昵称/题库/好友/记录等资料全部保留。
    不校验旧密码，也不要求与旧密码不同；新密码至少 6 位；账号不存在抛 ValueError。"""
    new_password = (new_password or "").strip()
    if not new_password:
        raise ValueError("新密码不能为空")
    if len(new_password) < 6:
        raise ValueError("新密码长度不能少于 6 位")
    conn = get_conn()
    r = conn.execute("SELECT id FROM users WHERE id=?", (uid,)).fetchone()
    if not r:
        conn.close()
        raise ValueError("账号不存在")
    conn.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(new_password), uid))
    conn.commit()
    conn.close()


def set_role(uid: int, role: str) -> None:
    """切换账号为子管理员 / 普通用户（仅总管理员后台调用）；不能直接指定 super，账号不存在抛 ValueError。"""
    if role not in (ROLE_SUB, ROLE_USER):
        raise ValueError("只能在子管理员与普通用户之间切换")
    conn = get_conn()
    r = conn.execute("SELECT id, role FROM users WHERE id=?", (uid,)).fetchone()
    if not r:
        conn.close()
        raise ValueError("账号不存在")
    conn.execute("UPDATE users SET role=? WHERE id=?", (role, uid))
    conn.commit()
    conn.close()


def init_default_admin() -> None:
    """首次启动时确保存在总管理员账号，并把无主数据归属到总管理员；已有总管理员则不再新建。"""
    conn = get_conn()
    # 1. 优先沿用已存在的总管理员，避免重复创建第二个 super
    super_row = conn.execute("SELECT id FROM users WHERE role=?", (ROLE_SUPER,)).fetchone()
    if super_row:
        admin_id = super_row["id"]
    else:
        # 2. 无总管理员时，沿用历史默认 admin 账号并提升为 super
        row = conn.execute("SELECT id FROM users WHERE username=?", (DEFAULT_ADMIN_USERNAME,)).fetchone()
        if row:
            admin_id = row["id"]
            conn.execute("UPDATE users SET role=? WHERE id=?", (ROLE_SUPER, admin_id))
        else:
            # 3. 都不存在才新建默认总管理员；继承旧版 settings 里的密码哈希，没有则用默认密码
            old_pwd = conn.execute(
                "SELECT value FROM settings WHERE key='password_hash' AND owner_id IS NULL"
            ).fetchone()
            pwd_hash = old_pwd["value"] if old_pwd else hash_password(DEFAULT_PASSWORD)
            cur = conn.execute(
                "INSERT INTO users(username, password_hash, role) VALUES(?, ?, ?)",
                (DEFAULT_ADMIN_USERNAME, pwd_hash, ROLE_SUPER),
            )
            admin_id = cur.lastrowid
            conn.execute("DELETE FROM settings WHERE key='password_hash'")

    # 无主的题库 / 个人偏好归属到管理员；secret 为全局密钥，保持 owner_id 为空
    conn.execute("UPDATE decks SET owner_id=? WHERE owner_id IS NULL", (admin_id,))
    conn.execute(
        "UPDATE settings SET owner_id=? WHERE owner_id IS NULL AND key<>?",
        (admin_id, SETTING_KEY_SECRET),
    )
    # 管理员默认错题自动移出阈值（仅在未设置过时写入）
    conn.execute(
        "INSERT OR IGNORE INTO settings(owner_id, key, value) VALUES(?, 'wrong_remove_streak', '3')",
        (admin_id,),
    )
    conn.commit()
    conn.close()


def create_token(user: dict) -> str:
    """登录成功后生成带用户 id 的签名 token。"""
    secret = _get_secret()
    payload = base64.urlsafe_b64encode(
        json.dumps({"uid": user["id"], "username": user["username"]}).encode()
    ).decode()
    sig = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_token(token: str) -> dict | None:
    """校验 token，返回载荷字典（含 uid）；无效返回 None。"""
    try:
        secret = _get_secret()
        payload, sig = token.split(".")
        expect = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expect):
            return None
        return json.loads(base64.urlsafe_b64decode(payload.encode()).decode())
    except Exception:
        return None


def require_auth(authorization: str = Header(default="")) -> dict:
    """FastAPI 依赖：受保护接口统一调用，返回当前登录账号；未登录抛 401。"""
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="未登录")
    token = authorization.removeprefix("Bearer ").strip()
    payload = verify_token(token)
    if not payload:
        raise HTTPException(status_code=401, detail="登录已失效，请重新登录")
    user = get_user(payload.get("uid"))
    if not user:
        raise HTTPException(status_code=401, detail="账号不存在，请重新登录")
    return user
