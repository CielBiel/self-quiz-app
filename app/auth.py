# -*- coding: utf-8 -*-
"""
鉴权模块：自用单用户的简单密码登录。
- 密码用 PBKDF2 哈希后存入 settings 表，不明文保存。
- 登录成功后颁发一个简单签名 token，后续请求在 Header 中携带校验。
"""
import hashlib
import hmac
import base64
import secrets

from fastapi import Header, HTTPException

from .database import get_conn

# 签名用的本机密钥（首次运行自动生成并写入数据库，避免硬编码）
SETTING_KEY_PWD = "password_hash"
SETTING_KEY_SECRET = "secret"
DEFAULT_PASSWORD = "admin123"  # 初始默认密码，登录后建议在设置里修改


def _get_secret() -> str:
    """读取/自动生成接口签名密钥。"""
    conn = get_conn()
    row = conn.execute("SELECT value FROM settings WHERE key=?", (SETTING_KEY_SECRET,)).fetchone()
    if row:
        return row["value"]
    secret = secrets.token_hex(16)
    conn.execute("INSERT INTO settings(key, value) VALUES(?, ?)", (SETTING_KEY_SECRET, secret))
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


def init_default_password() -> None:
    """首次启动时写入默认密码哈希。"""
    conn = get_conn()
    row = conn.execute("SELECT value FROM settings WHERE key=?", (SETTING_KEY_PWD,)).fetchone()
    if not row:
        conn.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?)",
            (SETTING_KEY_PWD, hash_password(DEFAULT_PASSWORD)),
        )
        conn.commit()
    conn.close()


def verify_login(password: str) -> bool:
    """校验登录密码是否正确。"""
    conn = get_conn()
    row = conn.execute("SELECT value FROM settings WHERE key=?", (SETTING_KEY_PWD,)).fetchone()
    conn.close()
    if not row:
        return False
    return verify_password(password, row["value"])


def change_password(old_password: str, new_password: str) -> None:
    """校验旧密码后更新为新密码；不满足条件时抛 ValueError，由接口层转成 400。"""
    new_password = (new_password or "").strip()
    if len(new_password) < 6:
        raise ValueError("新密码长度不能少于 6 位")
    conn = get_conn()
    row = conn.execute("SELECT value FROM settings WHERE key=?", (SETTING_KEY_PWD,)).fetchone()
    if not row or not verify_password(old_password, row["value"]):
        conn.close()
        raise ValueError("旧密码错误")
    conn.execute(
        "UPDATE settings SET value=? WHERE key=?",
        (hash_password(new_password), SETTING_KEY_PWD),
    )
    conn.commit()
    conn.close()


def create_token() -> str:
    """登录成功后生成签名 token。"""
    secret = _get_secret()
    payload = base64.urlsafe_b64encode(b"quiz-user").decode()
    sig = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_token(token: str) -> bool:
    """校验请求携带的 token 是否有效。"""
    try:
        secret = _get_secret()
        payload, sig = token.split(".")
        expect = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, expect)
    except Exception:
        return False


def require_auth(authorization: str = Header(default="")) -> None:
    """FastAPI 依赖：受保护接口统一调用，校验登录状态。"""
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="未登录")
    token = authorization.removeprefix("Bearer ").strip()
    if not verify_token(token):
        raise HTTPException(status_code=401, detail="登录已失效，请重新登录")
