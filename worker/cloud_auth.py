# -*- coding: utf-8 -*-
"""
云端鉴权（Python Workers + D1 版）。
- 单用户自用场景：密码用 salt + HMAC-SHA256 哈希后存 D1，不明文保存。
  说明：为适配 Workers 免费版 10ms CPU 限制，这里不做上万轮 PBKDF2 迭代，
  采用单次 HMAC-SHA256（对内网/自用单用户足够）。
- 登录成功颁发无状态签名 token；签名密钥首次启动自动生成并写入 D1。
"""
import base64
import hashlib
import hmac
import secrets

DEFAULT_PASSWORD = "admin123"  # 初始默认密码，登录后建议在设置中修改

SETTING_KEY_PWD = "password_hash"
SETTING_KEY_SECRET = "secret"


async def _get_setting(db, key: str):
    row = await db.first("SELECT value FROM settings WHERE key=?", key)
    return row["value"] if row else None


async def _set_setting(db, key: str, value: str) -> None:
    await db.run(
        "INSERT INTO settings(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        key, value,
    )


def hash_password(password: str) -> str:
    """salt:hash 形式存储；salt 随机生成。"""
    salt = secrets.token_hex(8)
    digest = hmac.new(salt.encode(), password.encode(), hashlib.sha256).hexdigest()
    return f"{salt}:{digest}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt, digest = stored.split(":")
        check = hmac.new(salt.encode(), password.encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(check, digest)
    except Exception:
        return False


async def ensure_defaults(db) -> None:
    """首次运行：没有密码哈希则写入默认密码；没有签名密钥则自动生成。"""
    if await _get_setting(db, SETTING_KEY_PWD) is None:
        await _set_setting(db, SETTING_KEY_PWD, hash_password(DEFAULT_PASSWORD))
    if await _get_setting(db, SETTING_KEY_SECRET) is None:
        await _set_setting(db, SETTING_KEY_SECRET, secrets.token_hex(16))


async def get_secret(db) -> str:
    secret = await _get_setting(db, SETTING_KEY_SECRET)
    if not secret:
        secret = secrets.token_hex(16)
        await _set_setting(db, SETTING_KEY_SECRET, secret)
    return secret


async def verify_login(db, password: str) -> bool:
    stored = await _get_setting(db, SETTING_KEY_PWD)
    if not stored:
        return False
    return verify_password(password, stored)


def create_token(secret: str) -> str:
    payload = base64.urlsafe_b64encode(b"quiz-user").decode()
    sig = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


async def verify_token(db, token: str) -> bool:
    try:
        secret = await get_secret(db)
        payload, sig = token.split(".")
        expect = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, expect)
    except Exception:
        return False
