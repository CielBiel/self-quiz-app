# -*- coding: utf-8 -*-
"""
自用刷题网站 · 后端入口（FastAPI）。
启动方式：
    cd quiz-app
    python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
"""
import os
import re
import json
import socket
import tempfile
import logging
import time
import threading
from pathlib import Path

from fastapi import FastAPI, Depends, HTTPException, UploadFile, File, Form
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import database, auth, answer_service, importer, llm_service, blank_slots
from .quiz_types import QUESTION_TYPES, OPTION_TYPES

# 日志输出到 stderr（systemd 采集进 journalctl），便于排查 AI 复检失败原因
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(name)s %(levelname)s: %(message)s",
)

app = FastAPI(title="自用刷题工具", version="0.1.0")

# 工程根目录，用于定位静态文件，避免依赖启动时的工作目录
BASE_DIR = Path(__file__).resolve().parent.parent
# 头像等上传文件存放目录，通过 /uploads 静态挂载对外访问
UPLOAD_DIR = BASE_DIR / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
# 头像图片大小上限（2MB）与允许的 MIME 类型
AVATAR_MAX_BYTES = 2 * 1024 * 1024
AVATAR_MIME = {"image/jpeg": "jpg", "image/png": "png"}


def _thumb_path(image_path: str | None) -> str | None:
    """由原图静态路径派生缩略图路径；原图为空或非导入截图时返回 None。"""
    if not image_path:
        return None
    m = re.match(r"^(/uploads/imports/[^/]+)/([^/]+)$", image_path)
    if not m:
        return None
    stem = Path(m.group(2)).stem
    return f"{m.group(1)}/thumbs/{stem}.jpg"


def _make_thumb(src: Path, dest: Path, max_width: int = 720, quality: int = 72) -> None:
    """把导入截图压缩成等比缩略图；失败交由调用方忽略，不阻断导入。"""
    from PIL import Image
    with Image.open(src) as im:
        im = im.convert("RGB")
        if im.width > max_width:
            ratio = max_width / im.width
            im = im.resize((max_width, max(1, round(im.height * ratio))), Image.LANCZOS)
        dest.parent.mkdir(parents=True, exist_ok=True)
        im.save(dest, "JPEG", quality=quality, optimize=True)


def _delete_question_image(image_path: str | None) -> None:
    """删除题目关联的导入截图：原图与派生缩略图；文件缺失/删除失败均忽略，不阻断主流程。

    题图静态路径形如 /uploads/imports/<batch>/<safe>，对应磁盘文件在 UPLOAD_DIR 之下。
    """
    if not image_path:
        return
    if not image_path.startswith("/uploads/"):
        return
    rel = image_path[len("/uploads/"):]
    targets = [UPLOAD_DIR / rel]
    thumb = _thumb_path(image_path)
    if thumb:
        targets.append(UPLOAD_DIR / thumb[len("/uploads/"):])
    for t in targets:
        try:
            if t.is_file():
                t.unlink()
        except OSError:
            logger.warning("题图删除失败：%s", t, exc_info=True)
    # 清理删除后留下的空 thumbs 子目录与批次目录（忽略非空/无权限等情况）
    try:
        batch_dir = UPLOAD_DIR / Path(rel).parent
        thumbs_dir = batch_dir / "thumbs"
        if thumbs_dir.is_dir() and not any(thumbs_dir.iterdir()):
            thumbs_dir.rmdir()
        if batch_dir.is_dir() and not any(batch_dir.iterdir()):
            batch_dir.rmdir()
    except OSError:
        pass
# 启动时初始化数据库与默认密码
def _lan_ips() -> list[str]:
    """枚举本机非回环 IPv4 地址，供手机/局域网访问时参考。"""
    ips: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith(("127.", "169.254.")):
                ips.append(ip)
    except OSError:
        pass
    if not ips:
        # 兜底：用 UDP 连接拿到出口网卡对应的本机 IP（不会真正发包）
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ips.append(s.getsockname()[0])
        except OSError:
            pass
        finally:
            s.close()
    return list(dict.fromkeys(ips))


def _print_access_urls(port: int = 8000):
    """启动后在控制台打印本机与局域网可访问地址。"""
    print("-" * 42)
    print("刷题服务已启动：")
    print(f"  本机访问：  http://127.0.0.1:{port}")
    for ip in _lan_ips():
        print(f"  局域网/手机：http://{ip}:{port}")
    print("-" * 42)


@app.on_event("startup")
def on_startup():
    database.init_db()
    auth.init_default_admin()
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    _print_access_urls()
    # 启动即清一次超期回收站条目，并起后台线程周期清理，不依赖用户打开回收站
    try:
        conn = database.get_conn()
        try:
            _purge_expired_all(conn)
            conn.commit()
        finally:
            conn.close()
    except Exception:
        logging.exception("启动清理回收站失败")
    threading.Thread(target=_trash_purge_loop, daemon=True).start()


# ---------- 数据模型 ----------
class LoginBody(BaseModel):
    username: str
    password: str


class AnswerBody(BaseModel):
    answer: str


class DeckCreateBody(BaseModel):
    name: str


class DeckOrderBody(BaseModel):
    order: list[int]


class DeckRenameBody(BaseModel):
    name: str


class DeckSettingBody(BaseModel):
    key: str
    value: str


class AiConfigBody(BaseModel):
    api_key: str = ""            # 空串表示不修改已有 Key
    enabled_review: bool = True
    enabled_essay: bool = True
    base_url: str = ""
    model: str = ""
    timeout: int | None = None


class OptionIn(BaseModel):
    label: str
    text: str


class QuestionEditBody(BaseModel):
    type: str
    content: str
    answer: str = ""
    analysis: str = ""
    options: list[OptionIn] = []


class AssistantBody(BaseModel):
    """AI 题库助手对话/扫描请求。"""
    deck_id: int
    message: str = ""
    mode: str = "chat"   # chat 对话 / scan 一键扫描纠错


class AssistantApplyBody(BaseModel):
    """采纳单条 AI 建议；action 为助手返回的单条建议 dict。"""
    deck_id: int
    action: dict = {}


# ---------- 鉴权与健康检查 ----------
@app.get("/api/health")
def health():
    return {"ok": True}


@app.post("/api/login")
def login(body: LoginBody):
    user = auth.verify_login(body.username, body.password)
    if not user:
        raise HTTPException(status_code=401, detail="名字或密码错误")
    if user["status"] != "active":
        raise HTTPException(status_code=403, detail="账号待审核，请联系管理员通过后再登录")
    return {"token": auth.create_token(user), "id": user["id"], "username": user["username"], "nickname": user["nickname"], "role": user["role"]}


@app.post("/api/register")
def register(body: LoginBody):
    """自助注册：新账号默认待审核（pending），不颁发 token，审核通过后方可登录。"""
    try:
        uid = auth.create_user(body.username, body.password, role="user", status="pending")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"id": uid, "message": "注册成功，等待管理员审核通过后即可登录"}


@app.get("/api/me", dependencies=[Depends(auth.require_auth)])
def get_me(current: dict = Depends(auth.require_auth)):
    """返回当前登录账号信息（供前端刷新角色身份）。"""
    return {"id": current["id"], "username": current["username"], "nickname": current["nickname"], "role": current["role"]}


# ---------- 归属校验辅助 ----------
def _owned_deck(conn, deck_id: int, uid: int):
    """返回归属当前用户且未删除的题库；不属于或已删除则 None。"""
    return conn.execute(
        "SELECT * FROM decks WHERE id=? AND owner_id=? AND deleted_at IS NULL", (deck_id, uid)
    ).fetchone()


def _owned_question(conn, question_id: int, uid: int):
    """返回归属当前用户、未删除且已确认的题目（经所属题库校验）；不属于/已删除/待确认则 None。"""
    return conn.execute(
        """
        SELECT q.* FROM questions q JOIN decks d ON q.deck_id = d.id
        WHERE q.id=? AND d.owner_id=? AND q.deleted_at IS NULL AND q.status='approved'
        """,
        (question_id, uid),
    ).fetchone()


def _readable_deck(conn, deck_id: int, uid: int):
    """可读题库：本人所有，或与本人互为好友且题库公开；已删除不可读。"""
    row = conn.execute("SELECT * FROM decks WHERE id=? AND deleted_at IS NULL", (deck_id,)).fetchone()
    if not row:
        return None
    if row["owner_id"] == uid:
        return row
    if row["is_public"] == 1 and _friend_id(conn, uid, row["owner_id"]) is not None:
        return row
    return None


def _readable_question(conn, question_id: int, uid: int):
    """可读题目：所属题库对本人可读（本人所有或好友公开）；已删除不可读。"""
    return conn.execute(
        """
        SELECT q.* FROM questions q JOIN decks d ON q.deck_id = d.id
        WHERE q.id=? AND q.deleted_at IS NULL AND q.status='approved' AND (
            d.owner_id=?
            OR (d.is_public=1 AND EXISTS (
                SELECT 1 FROM friendships f
                WHERE (f.user_a=? AND f.user_b=d.owner_id)
                   OR (f.user_b=? AND f.user_a=d.owner_id)
            ))
        )
        """,
        (question_id, uid, uid, uid),
    ).fetchone()


def require_manager(current: dict = Depends(auth.require_auth)) -> dict:
    """管理员（总管理员 / 子管理员）依赖：账号管理、资料审批、加人删人。"""
    if not auth.is_manager(current["role"]):
        raise HTTPException(status_code=403, detail="仅管理员可操作")
    return current


def require_super(current: dict = Depends(auth.require_auth)) -> dict:
    """总管理员依赖：仅 super 可继续，用于 AI 配置与子管理员任命。"""
    if current["role"] != auth.ROLE_SUPER:
        raise HTTPException(status_code=403, detail="仅总管理员可操作")
    return current


def _mask_api_key(key: str) -> str:
    """掩码展示 API Key：保留前 3 位与后 4 位，不回显明文。"""
    k = (key or "").strip()
    if not k:
        return ""
    if len(k) <= 6:
        return "••••"
    return f"{k[:3]}••••{k[-4:]}"


def _ai_on(value) -> bool:
    return str(value) in ("1", "true", "True", "on", "yes")


# ---------- 全局 AI（DeepSeek）配置：仅总管理员 ----------
@app.get("/api/ai/config", dependencies=[Depends(require_super)])
def get_ai_config(admin: dict = Depends(require_super)):
    """读取当前 AI 配置；Key 仅返回掩码，不下发明文。"""
    llm_service.refresh_config_from_db()
    cfg = llm_service.get_config()
    return {
        "has_key": bool(cfg["api_key"].strip()),
        "api_key_masked": _mask_api_key(cfg["api_key"]),
        "enabled_review": _ai_on(cfg["enabled_review"]),
        "enabled_essay": _ai_on(cfg["enabled_essay"]),
        "base_url": cfg["base_url"],
        "model": cfg["model"],
        "timeout": int(float(cfg["timeout"] or 20)),
    }


@app.put("/api/ai/config", dependencies=[Depends(require_super)])
def save_ai_config(body: AiConfigBody, admin: dict = Depends(require_super)):
    """保存 AI 配置；api_key 留空表示不修改已有 Key。保存后热刷新服务层。"""
    conn = database.get_conn()

    def upsert(key: str, value) -> None:
        conn.execute(
            """
            INSERT INTO ai_config(key, value) VALUES(?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, str(value)),
        )

    if body.api_key.strip():
        upsert("api_key", body.api_key.strip())
    upsert("enabled_review", "1" if body.enabled_review else "0")
    upsert("enabled_essay", "1" if body.enabled_essay else "0")
    if body.base_url.strip():
        upsert("base_url", body.base_url.strip().rstrip("/"))
    if body.model.strip():
        upsert("model", body.model.strip())
    if body.timeout is not None:
        upsert("timeout", max(5, min(120, int(body.timeout))))
    conn.commit()
    conn.close()

    llm_service.refresh_config_from_db()
    return {"ok": True}


# ---------- 题库 ----------
@app.get("/api/decks", dependencies=[Depends(auth.require_auth)])
def list_decks(current: dict = Depends(auth.require_auth)):
    """当前账号名下的全部题库及题量。"""
    conn = database.get_conn()
    rows = conn.execute(
        """
        SELECT d.id, d.name, d.source, d.sort_order, d.is_public, d.updated_at,
               (SELECT COUNT(*) FROM questions q WHERE q.deck_id = d.id AND q.deleted_at IS NULL AND q.status='approved') AS question_count,
               (SELECT COUNT(*) FROM questions q WHERE q.deck_id = d.id AND q.deleted_at IS NULL AND q.status='pending') AS pending_count
        FROM decks d WHERE d.owner_id=? AND d.deleted_at IS NULL
        ORDER BY d.sort_order ASC, d.updated_at DESC
        """,
        (current["id"],),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ---------- 待确认队列（AI 复检人工逐条确认） ----------
def _owned_review(conn, qid: int, uid: int):
    """归属当前账号、未删除的待确认题（不限 status，供接受/驳回校验）。"""
    return conn.execute(
        """
        SELECT q.* FROM questions q JOIN decks d ON q.deck_id = d.id
        WHERE q.id=? AND d.owner_id=? AND q.deleted_at IS NULL
        """,
        (qid, uid),
    ).fetchone()


def _load_pending(q) -> dict:
    """组装待确认题：当前建议 + 原题快照对照。"""
    conn = database.get_conn()
    options = [
        dict(r) for r in conn.execute(
            "SELECT label, text FROM options WHERE question_id=? ORDER BY label", (q["id"],)
        )
    ]
    try:
        orig_options = json.loads(q["orig_options"]) if q["orig_options"] else []
    except json.JSONDecodeError:
        orig_options = []
    conn.close()
    return {
        "id": q["id"],
        "type": q["type"],
        "content": q["content"],
        "answer": q["answer"],
        "analysis": q["analysis"],
        "issue": q["issue"],
        "ai_fixed": q["ai_fixed"],
        "image_path": q["image_path"] if "image_path" in q.keys() else None,
        "thumb_path": _thumb_path(q["image_path"] if "image_path" in q.keys() else None),
        "options": options,
        "original": {
            "type": q["orig_type"],
            "content": q["orig_content"],
            "options": orig_options,
            "answer": q["orig_answer"],
        },
    }


@app.get("/api/review/pending", dependencies=[Depends(auth.require_auth)])
def list_pending(deck_id: int | None = None, current: dict = Depends(auth.require_auth)):
    """当前账号名下全部待确认题（可按题库过滤）。"""
    conn = database.get_conn()
    sql = """
        SELECT q.*, d.name AS deck_name FROM questions q
        JOIN decks d ON q.deck_id = d.id
        WHERE d.owner_id=? AND q.deleted_at IS NULL AND q.status='pending'
    """
    params: list = [current["id"]]
    if deck_id:
        sql += " AND q.deck_id=?"
        params.append(deck_id)
    sql += " ORDER BY q.deck_id, q.order_no"
    rows = conn.execute(sql, params).fetchall()
    result = []
    for r in rows:
        item = _load_pending(r)
        item["deck_id"] = r["deck_id"]
        item["deck_name"] = r["deck_name"]
        result.append(item)
    conn.close()
    return result


@app.get("/api/review/pending/count", dependencies=[Depends(auth.require_auth)])
def pending_count(current: dict = Depends(auth.require_auth)):
    """当前账号名下全部待确认题数量（上传页入口角标用，轻量计数）。"""
    conn = database.get_conn()
    row = conn.execute(
        """
        SELECT COUNT(*) AS n FROM questions q
        JOIN decks d ON q.deck_id = d.id
        WHERE d.owner_id=? AND q.deleted_at IS NULL AND q.status='pending'
        """,
        (current["id"],),
    ).fetchone()
    conn.close()
    return {"count": row["n"] or 0}


@app.post("/api/review/{qid}/accept", dependencies=[Depends(auth.require_auth)])
def accept_pending(qid: int, current: dict = Depends(auth.require_auth)):
    """接受 AI 建议：转为可练习题，清空原题快照。"""
    conn = database.get_conn()
    q = _owned_review(conn, qid, current["id"])
    if not q or q["status"] != "pending":
        conn.close()
        raise HTTPException(status_code=404, detail="题目不存在")
    image_path = q["image_path"]
    conn.execute(
        """
        UPDATE questions SET status='approved', image_path=NULL,
          orig_type=NULL, orig_content=NULL, orig_options=NULL, orig_answer=NULL, issue=NULL,
          updated_at=datetime('now','localtime')
        WHERE id=?
        """,
        (qid,),
    )
    conn.commit()
    conn.close()
    # 题目确认无误后，导入截图不再保留：删除原图与缩略图
    _delete_question_image(image_path)
    return {"ok": True}


@app.post("/api/review/{qid}/reject", dependencies=[Depends(auth.require_auth)])
def reject_pending(qid: int, current: dict = Depends(auth.require_auth)):
    """驳回建议：删除该待确认题及其选项。"""
    conn = database.get_conn()
    q = _owned_review(conn, qid, current["id"])
    if not q:
        conn.close()
        raise HTTPException(status_code=404, detail="题目不存在")
    image_path = q["image_path"]
    conn.execute("DELETE FROM options WHERE question_id=?", (qid,))
    conn.execute("DELETE FROM questions WHERE id=?", (qid,))
    conn.commit()
    conn.close()
    # 驳回删题后，同步删除对应的导入截图
    _delete_question_image(image_path)
    return {"ok": True}


@app.post("/api/review/accept-all", dependencies=[Depends(auth.require_auth)])
def accept_all_pending(deck_id: int | None = None, current: dict = Depends(auth.require_auth)):
    """批量接受：某题库（或全部）待确认题一次性转为可练习。"""
    conn = database.get_conn()
    where = "deck_id IN (SELECT id FROM decks WHERE owner_id=?) AND status='pending' AND deleted_at IS NULL"
    params: list = [current["id"]]
    if deck_id:
        where += " AND deck_id=?"
        params.append(deck_id)
    # 先取出待通过题目的题图，供通过后清理磁盘文件
    rows = conn.execute(
        f"SELECT id, image_path FROM questions WHERE {where}", params,
    ).fetchall()
    image_paths = [r["image_path"] for r in rows]
    cur = conn.execute(
        f"""
        UPDATE questions SET status='approved', image_path=NULL,
          orig_type=NULL, orig_content=NULL, orig_options=NULL, orig_answer=NULL, issue=NULL,
          updated_at=datetime('now','localtime')
        WHERE {where}
        """,
        params,
    )
    conn.commit()
    conn.close()
    for image_path in image_paths:
        _delete_question_image(image_path)
    return {"ok": True, "count": cur.rowcount}


@app.post("/api/review/reject-all", dependencies=[Depends(auth.require_auth)])
def reject_all_pending(deck_id: int | None = None, current: dict = Depends(auth.require_auth)):
    """批量驳回：删除某题库（或全部）待确认题及其选项、导入截图，不可恢复。"""
    conn = database.get_conn()
    where = "deck_id IN (SELECT id FROM decks WHERE owner_id=?) AND status='pending' AND deleted_at IS NULL"
    params: list = [current["id"]]
    if deck_id:
        where += " AND deck_id=?"
        params.append(deck_id)
    rows = conn.execute(
        f"SELECT id, image_path FROM questions WHERE {where}", params,
    ).fetchall()
    ids = [r["id"] for r in rows]
    image_paths = [r["image_path"] for r in rows]
    if ids:
        marks = ",".join("?" for _ in ids)
        conn.execute(f"DELETE FROM options WHERE question_id IN ({marks})", ids)
        cur = conn.execute(f"DELETE FROM questions WHERE id IN ({marks})", ids)
        count = cur.rowcount
    else:
        count = 0
    conn.commit()
    conn.close()
    for image_path in image_paths:
        _delete_question_image(image_path)
    return {"ok": True, "count": count}


# 题干疑似行内选项残留（A. / B.、）
_RE_INLINE_OPTION = re.compile(r"[A-H]\s*[.、．]\s*\S")
# 题干只剩答案标记
_RE_ONLY_ANSWER = re.compile(r"^\s*(正确答案|答案|【答案】)\s*[:：]?\s*[A-H对错正确错误]?\s*$")


def _detect_suspicious(conn, uid: int) -> list:
    """扫描本人已确认题，按启发式规则挑出可疑题。"""
    rows = conn.execute(
        """
        SELECT q.* FROM questions q JOIN decks d ON q.deck_id = d.id
        WHERE d.owner_id=? AND q.deleted_at IS NULL AND q.status='approved'
        """,
        (uid,),
    ).fetchall()
    suspicious = []
    for r in rows:
        reasons = []
        opts = [
            dict(x) for x in conn.execute(
                "SELECT label, text FROM options WHERE question_id=?", (r["id"],)
            )
        ]
        if r["type"] not in QUESTION_TYPES:
            reasons.append("题型识别异常")
        if not (r["content"] or "").strip():
            reasons.append("题干为空")
        if r["type"] in OPTION_TYPES and not opts:
            reasons.append("客观题缺少选项")
        if _RE_INLINE_OPTION.search(r["content"] or "") and not opts:
            reasons.append("题干疑似串行选项未拆分")
        if _RE_ONLY_ANSWER.match(r["content"] or ""):
            reasons.append("题干只剩答案标记")
        if reasons:
            suspicious.append({"row": r, "options": opts, "reasons": reasons})
    return suspicious


@app.get("/api/review/detect", dependencies=[Depends(auth.require_auth)])
def detect_suspicious(current: dict = Depends(auth.require_auth)):
    """列出已确认题中的可疑题清单（不改动数据）。"""
    conn = database.get_conn()
    suspicious = _detect_suspicious(conn, current["id"])
    result = [
        {"id": s["row"]["id"], "type": s["row"]["type"], "content": s["row"]["content"],
         "reasons": s["reasons"]}
        for s in suspicious
    ]
    conn.close()
    return result


@app.post("/api/review/backfill", dependencies=[Depends(auth.require_auth)])
def backfill_suspicious(current: dict = Depends(auth.require_auth)):
    """把现有可疑题转回待确认并跑 AI 复检（回填历史脏题）。"""
    conn = database.get_conn()
    suspicious = _detect_suspicious(conn, current["id"])
    count = 0
    for s in suspicious:
        r = s["row"]
        raw = {
            "type": r["type"],
            "content": r["content"],
            "options": s["options"],
            "answer": r["answer"],
            "analysis": r["analysis"] or "",
        }
        result = importer._review_one(raw)
        conn.execute(
            """
            UPDATE questions SET type=?, content=?, answer=?, analysis=?,
              status='pending', ai_fixed=?, issue=?,
              orig_type=?, orig_content=?, orig_options=?, orig_answer=?,
              updated_at=datetime('now','localtime')
            WHERE id=?
            """,
            (
                result["type"], result["content"], result["answer"], result["analysis"],
                result["ai_fixed"], result["issue"],
                raw["type"], raw["content"],
                json.dumps(raw["options"], ensure_ascii=False), raw["answer"], r["id"],
            ),
        )
        # 用建议选项整体替换；判断题也保留 A/B 选项记录（前端不渲染字母选项）
        conn.execute("DELETE FROM options WHERE question_id=?", (r["id"],))
        for opt in result["options"]:
            conn.execute(
                "INSERT INTO options (question_id, label, text) VALUES (?, ?, ?)",
                (r["id"], opt["label"], opt["text"]),
            )
        count += 1
    conn.commit()
    conn.close()
    return {"backfilled": count}


# ---------- AI 题库助手（对话建议，人工确认后落地） ----------

# 打包进模型上下文的题目上限，超出截断以避免超出 token 限制
_ASSISTANT_CTX_LIMIT = 80


def _assistant_context(conn, deck_id: int, uid: int):
    """打包题库未删题为助手上下文文本；返回 (题库名, 题目文本)，题库不可读时名为 None。"""
    deck = _owned_deck(conn, deck_id, uid)
    if not deck:
        return None, ""
    rows = conn.execute(
        "SELECT q.* FROM questions q WHERE q.deck_id=? AND q.deleted_at IS NULL "
        "ORDER BY q.status, q.order_no",
        (deck_id,),
    ).fetchall()
    lines = []
    for r in rows[:_ASSISTANT_CTX_LIMIT]:
        opts = [dict(x) for x in conn.execute(
            "SELECT label, text FROM options WHERE question_id=? ORDER BY label", (r["id"],))]
        opt_txt = "；".join(f'{o["label"]}.{o["text"]}' for o in opts)
        lines.append(
            f'[{r["id"]}|{r["type"]}] {r["content"]}｜选项: {opt_txt}｜答案: {r["answer"]}｜解析: {r["analysis"] or ""}'
        )
    text = "\n".join(lines)
    if len(rows) > _ASSISTANT_CTX_LIMIT:
        text += f"\n（仅列出前 {_ASSISTANT_CTX_LIMIT} 题，其余 {len(rows) - _ASSISTANT_CTX_LIMIT} 题未带入上下文）"
    return deck["name"], text


@app.post("/api/ai/assistant", dependencies=[Depends(auth.require_auth)])
def ai_assistant(body: AssistantBody, current: dict = Depends(auth.require_auth)):
    """AI 题库助手：基于当前题库给出修改/删除/补题/提示建议（本接口不落库）。"""
    llm_service.refresh_config_from_db()
    conn = database.get_conn()
    deck_name, questions_text = _assistant_context(conn, body.deck_id, current["id"])
    conn.close()
    if deck_name is None:
        raise HTTPException(status_code=404, detail="题库不存在")
    if not llm_service.enabled():
        raise HTTPException(status_code=400, detail="未配置 DeepSeek API Key，请到 AI 管理配置")

    # scan 模式：固定让模型扫描全库找问题；chat 模式用用户输入
    scan_prompt = "请扫描当前题库，找出题干、选项、答案疑似有误或不规范的题目，并给出修改、删除、补题或提示建议。"
    message = scan_prompt if body.mode == "scan" else body.message
    result = llm_service.assistant_chat(deck_name, questions_text, message)
    if result is None:
        raise HTTPException(status_code=502, detail="AI 调用失败，请稍后再试")
    return result


@app.post("/api/ai/assistant/apply", dependencies=[Depends(auth.require_auth)])
def ai_assistant_apply(body: AssistantApplyBody, current: dict = Depends(auth.require_auth)):
    """采纳单条 AI 建议：后端二次校验归属后落地到题库（补题进入待确认队列）。"""
    conn = database.get_conn()
    deck = _owned_deck(conn, body.deck_id, current["id"])
    if not deck:
        conn.close()
        raise HTTPException(status_code=404, detail="题库不存在")

    act = body.action or {}
    kind = act.get("kind")
    if kind not in ("edit", "delete", "add", "suggest"):
        conn.close()
        raise HTTPException(status_code=400, detail="不支持的建议类型")

    # 纯提示：不改动数据
    if kind == "suggest":
        conn.close()
        return {"ok": True, "applied": "suggest"}

    # 补题：写入待确认队列（status=pending）
    if kind == "add":
        qd = act.get("question") or {}
        qtype = (qd.get("type") or "essay").strip()
        content = (qd.get("content") or "").strip()
        if qtype not in QUESTION_TYPES:
            conn.close()
            raise HTTPException(status_code=400, detail="题型不合法")
        if not content:
            conn.close()
            raise HTTPException(status_code=400, detail="题干不能为空")
        answer = (qd.get("answer") or "").strip()
        if qtype == "multi":
            answer = ",".join(sorted(set(ch for ch in answer if ch.isalpha())))
        if qtype == "judge" and answer not in ("对", "错"):
            conn.close()
            raise HTTPException(status_code=400, detail="判断题答案须为 对/错")
        order_row = conn.execute(
            "SELECT COALESCE(MAX(order_no), 0) AS m FROM questions WHERE deck_id=? AND deleted_at IS NULL",
            (body.deck_id,),
        ).fetchone()
        cur = conn.execute(
            """
            INSERT INTO questions (deck_id, type, content, answer, analysis, order_no, status, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, 'pending', datetime('now','localtime'))
            """,
            (body.deck_id, qtype, content, answer,
             (qd.get("analysis") or "").strip(), order_row["m"] + 1),
        )
        qid = cur.lastrowid
        for opt in qd.get("options", []) or []:
            if isinstance(opt, dict) and opt.get("text"):
                conn.execute(
                    "INSERT INTO options (question_id, label, text) VALUES (?, ?, ?)",
                    (qid, str(opt.get("label", "")).strip() or "A", str(opt["text"]).strip()),
                )
        conn.commit()
        conn.close()
        return {"ok": True, "applied": "add", "id": qid}

    # edit / delete：绑定现有题，宽归属校验（待确认 / 已通过均可），并限定同题库
    try:
        qid = int(act.get("question_id"))
    except (TypeError, ValueError):
        conn.close()
        raise HTTPException(status_code=400, detail="缺少题目 id")
    q = _owned_review(conn, qid, current["id"])
    if not q or q["deck_id"] != body.deck_id:
        conn.close()
        raise HTTPException(status_code=404, detail="题目不存在")

    if kind == "delete":
        conn.execute(
            "UPDATE questions SET deleted_at=datetime('now','localtime'), updated_at=datetime('now','localtime') WHERE id=?", (qid,),
        )
        conn.commit()
        conn.close()
        return {"ok": True, "applied": "delete", "id": qid}

    # edit：整理后整体替换题干/选项/答案/解析，保留原 status
    qd = act.get("question") or {}
    qtype = (qd.get("type") or q["type"]).strip()
    content = (qd.get("content") or q["content"]).strip()
    if qtype not in QUESTION_TYPES:
        conn.close()
        raise HTTPException(status_code=400, detail="题型不合法")
    if not content:
        conn.close()
        raise HTTPException(status_code=400, detail="题干不能为空")
    answer = (qd.get("answer") or q["answer"]).strip()
    if qtype == "multi":
        answer = ",".join(sorted(set(ch for ch in answer if ch.isalpha())))
    if qtype == "judge" and answer not in ("对", "错"):
        conn.close()
        raise HTTPException(status_code=400, detail="判断题答案须为 对/错")
    analysis = (qd.get("analysis") or "").strip()

    conn.execute(
        "UPDATE questions SET type=?, content=?, answer=?, analysis=?, updated_at=datetime('now','localtime') WHERE id=?",
        (qtype, content, answer, analysis, qid),
    )
    conn.execute("DELETE FROM options WHERE question_id=?", (qid,))
    for opt in qd.get("options", []) or []:
        if isinstance(opt, dict) and opt.get("text"):
            conn.execute(
                "INSERT INTO options (question_id, label, text) VALUES (?, ?, ?)",
                (qid, str(opt.get("label", "")).strip() or "A", str(opt["text"]).strip()),
            )
    conn.commit()
    conn.close()
    return {"ok": True, "applied": "edit", "id": qid}


@app.post("/api/decks", dependencies=[Depends(auth.require_auth)])
def create_deck(body: DeckCreateBody, current: dict = Depends(auth.require_auth)):
    """新建一个空白题库，归属当前账号，返回题库 id 与名称。"""
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="题库名称不能为空")
    conn = database.get_conn()
    cur = conn.execute(
        "INSERT INTO decks(owner_id, name, source) VALUES(?, ?, ?)",
        (current["id"], name, ""),
    )
    deck_id = cur.lastrowid
    conn.commit()
    conn.close()
    return {"id": deck_id, "name": name}


@app.put("/api/decks/order", dependencies=[Depends(auth.require_auth)])
def save_deck_order(body: DeckOrderBody, current: dict = Depends(auth.require_auth)):
    """保存题库自定义拖拽顺序：按传入 id 数组顺序写入 sort_order（越小越靠前）。"""
    conn = database.get_conn()
    valid = {r["id"] for r in conn.execute(
        "SELECT id FROM decks WHERE owner_id=? AND deleted_at IS NULL", (current["id"],)
    ).fetchall()}
    for idx, deck_id in enumerate(body.order):
        if deck_id in valid:
            conn.execute("UPDATE decks SET sort_order=? WHERE id=?", (idx, deck_id))
    conn.commit()
    conn.close()
    return {"ok": True}


@app.delete("/api/decks/{deck_id}", dependencies=[Depends(auth.require_auth)])
def delete_deck(deck_id: int, current: dict = Depends(auth.require_auth)):
    """软删除整套题库：进入回收站，3 天内可恢复，超期或彻底删除才物理清除。"""
    conn = database.get_conn()
    deck = _owned_deck(conn, deck_id, current["id"])
    if not deck:
        conn.close()
        raise HTTPException(status_code=404, detail="题库不存在")
    conn.execute(
        "UPDATE decks SET deleted_at=datetime('now','localtime') WHERE id=?",
        (deck_id,),
    )
    conn.commit()
    conn.close()
    return {"ok": True}


@app.put("/api/decks/{deck_id}", dependencies=[Depends(auth.require_auth)])
def rename_deck(deck_id: int, body: DeckRenameBody, current: dict = Depends(auth.require_auth)):
    """重命名题库：仅改显示名称，保留导入时的原始来源文件名；归属校验、非空、限长、禁止同账号重名。"""
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="题库名称不能为空")
    if len(name) > 30:
        raise HTTPException(status_code=400, detail="题库名称不能超过 30 个字")
    conn = database.get_conn()
    deck = _owned_deck(conn, deck_id, current["id"])
    if not deck:
        conn.close()
        raise HTTPException(status_code=404, detail="题库不存在")
    # 同账号下排除自身后，不允许重名
    dup = conn.execute(
        "SELECT id FROM decks WHERE owner_id=? AND name=? AND id<>? AND deleted_at IS NULL",
        (current["id"], name, deck_id),
    ).fetchone()
    if dup:
        conn.close()
        raise HTTPException(status_code=400, detail="已有同名题库，请换个名称")
    conn.execute(
        "UPDATE decks SET name=?, updated_at=datetime('now','localtime') WHERE id=?",
        (name, deck_id),
    )
    conn.commit()
    conn.close()
    return {"ok": True, "name": name}


def _load_question(q) -> dict:
    """把题目行 + 选项 + 记录状态组装成前端需要的字典。"""
    conn = database.get_conn()
    options = [
        dict(r) for r in conn.execute(
            "SELECT label, text FROM options WHERE question_id=? ORDER BY label", (q["id"],)
        )
    ]
    conn.close()
    def _num(key):
        return q[key] if key in q.keys() else 0

    return {
        "id": q["id"],
        "type": q["type"],
        "content": q["content"],
        "answer": q["answer"],
        "analysis": q["analysis"],
        "note": q["note"],
        "image_path": q["image_path"] if "image_path" in q.keys() else None,
        "thumb_path": _thumb_path(q["image_path"] if "image_path" in q.keys() else None),
        "options": options,
        "record": {
            "times": _num("times"),
            "correct_times": _num("correct_times"),
            "streak": _num("streak"),
            "last_result": q["last_result"] if "last_result" in q.keys() else None,
            "is_wrong": _num("is_wrong"),
            "is_favorite": _num("is_favorite"),
            "is_chop": _num("is_chop"),
        },
    }


@app.get("/api/decks/{deck_id}/questions", dependencies=[Depends(auth.require_auth)])
def list_questions(deck_id: int, mode: str = "order", current: dict = Depends(auth.require_auth)):
    """
    某题库下的题目列表。
    mode: order 顺序 / wrong 错题 / favorite 收藏 / chop 斩题
    题库归属本人，或为好友公开题库时可读；记录按当前做题人隔离。
    """
    conn = database.get_conn()
    if not _readable_deck(conn, deck_id, current["id"]):
        conn.close()
        raise HTTPException(status_code=404, detail="题库不存在")

    uid = current["id"]
    sql = """
        SELECT q.*, r.times, r.correct_times, r.streak, r.last_result, r.is_wrong, r.is_favorite, r.is_chop
        FROM questions q LEFT JOIN records r ON r.question_id = q.id AND r.user_id = ?
        WHERE q.deck_id = ? AND q.deleted_at IS NULL AND q.status='approved'
    """
    params: list = [uid]
    if mode == "wrong":
        sql += " AND r.is_wrong = 1"
    elif mode == "favorite":
        sql += " AND r.is_favorite = 1"
    elif mode == "chop":
        sql += " AND r.is_chop = 1"
    sql += " ORDER BY q.order_no"

    rows = conn.execute(sql, params + [deck_id]).fetchall()
    conn.close()
    return [_load_question(r) for r in rows]


@app.get("/api/decks/{deck_id}/cache-manifest", dependencies=[Depends(auth.require_auth)])
def deck_cache_manifest(deck_id: int, current: dict = Depends(auth.require_auth)):
    """题目级缓存清单：供 APP 比对本地缓存并增量拉取变更题。

    口径与练习列表一致：未删除、已通过的题；返回题库更新时间、题量及每题 id + updated_at。
    """
    conn = database.get_conn()
    deck = _readable_deck(conn, deck_id, current["id"])
    if not deck:
        conn.close()
        raise HTTPException(status_code=404, detail="题库不存在")
    rows = conn.execute(
        """
        SELECT id, updated_at FROM questions
        WHERE deck_id=? AND deleted_at IS NULL AND status='approved'
        ORDER BY order_no
        """,
        (deck_id,),
    ).fetchall()
    conn.close()
    return {
        "deck_id": deck_id,
        "deck_updated_at": deck["updated_at"],
        "question_count": len(rows),
        "questions": [{"id": r["id"], "updated_at": r["updated_at"]} for r in rows],
    }


@app.get("/api/questions/{question_id}", dependencies=[Depends(auth.require_auth)])
def get_question(question_id: int, current: dict = Depends(auth.require_auth)):
    """单题详情。"""
    conn = database.get_conn()
    q = _readable_question(conn, question_id, current["id"])
    conn.close()
    if not q:
        raise HTTPException(status_code=404, detail="题目不存在")
    return _load_question(q)


@app.put("/api/questions/{question_id}", dependencies=[Depends(auth.require_auth)])
def update_question(question_id: int, body: QuestionEditBody, current: dict = Depends(auth.require_auth)):
    """保存题目编辑：更新题型/题干/答案/解析，并整体替换选项。"""
    if body.type not in QUESTION_TYPES:
        raise HTTPException(status_code=400, detail="题型不合法")

    conn = database.get_conn()
    # 待确认（pending）题同样允许主人手动编辑：仅校验本人未删，不限制 status；
    # UPDATE 语句不动 status，保存后仍留在待确认队列，需再次「接受建议」才入库。
    q = conn.execute(
        """
        SELECT q.* FROM questions q JOIN decks d ON q.deck_id=d.id
        WHERE q.id=? AND d.owner_id=? AND q.deleted_at IS NULL
        """,
        (question_id, current["id"]),
    ).fetchone()
    if not q:
        conn.close()
        raise HTTPException(status_code=404, detail="题目不存在")

    if not body.content.strip():
        conn.close()
        raise HTTPException(status_code=400, detail="题干不能为空")

    answer = body.answer.strip()
    if body.type == "multi":
        # 多选答案归一为字母大写、去重、逗号分隔
        answer = ",".join(sorted(set(ch.upper() for ch in answer if ch.isalpha())))
    elif body.type == "single":
        answer = "".join(ch.upper() for ch in answer if ch.isalpha())

    content = body.content.strip()
    if body.type == "blank":
        # 规整题干空位为标准下划线，括号抽出答案仅在答案为空时补入
        content, extracted = blank_slots.normalize_blank_stem(content)
        answer = blank_slots.resolve_blank_answer(answer, extracted)

    conn.execute(
        """
        UPDATE questions SET type=?, content=?, answer=?, analysis=?, updated_at=datetime('now','localtime') WHERE id=?
        """,
        (body.type, content, answer, body.analysis.strip(), question_id),
    )
    # 整体替换选项：先清旧选项，再写入新选项；判断题也保留 A/B 选项记录
    conn.execute("DELETE FROM options WHERE question_id=?", (question_id,))
    for opt in body.options:
        conn.execute(
            "INSERT INTO options (question_id, label, text) VALUES (?, ?, ?)",
            (question_id, opt.label.strip(), opt.text.strip()),
        )
    conn.commit()
    conn.close()
    return {"ok": True}


@app.delete("/api/questions/{question_id}", dependencies=[Depends(auth.require_auth)])
def delete_question(question_id: int, current: dict = Depends(auth.require_auth)):
    """软删除单道题：进入回收站，3 天内可恢复，超期或彻底删除才物理清除。"""
    conn = database.get_conn()
    q = _owned_question(conn, question_id, current["id"])
    if not q:
        conn.close()
        raise HTTPException(status_code=404, detail="题目不存在")
    conn.execute(
        "UPDATE questions SET deleted_at=datetime('now','localtime'), updated_at=datetime('now','localtime') WHERE id=?",
        (question_id,),
    )
    conn.commit()
    conn.close()
    return {"ok": True}


@app.post("/api/decks/{deck_id}/questions", dependencies=[Depends(auth.require_auth)])
def add_question(deck_id: int, body: QuestionEditBody, current: dict = Depends(auth.require_auth)):
    """在指定题库下手动新增一道题（题型/题干/选项/答案/解析）。"""
    if body.type not in QUESTION_TYPES:
        raise HTTPException(status_code=400, detail="题型不合法")

    conn = database.get_conn()
    deck = _owned_deck(conn, deck_id, current["id"])
    if not deck:
        conn.close()
        raise HTTPException(status_code=404, detail="题库不存在")

    content = body.content.strip()
    if not content:
        conn.close()
        raise HTTPException(status_code=400, detail="题干不能为空")

    answer = body.answer.strip()
    if body.type == "multi":
        # 多选答案归一为字母大写、去重、逗号分隔
        answer = ",".join(sorted(set(ch.upper() for ch in answer if ch.isalpha())))
    elif body.type == "single":
        answer = "".join(ch.upper() for ch in answer if ch.isalpha())
    if body.type == "judge" and answer not in ("对", "错"):
        conn.close()
        raise HTTPException(status_code=400, detail="判断题答案须为 对/错")

    if body.type == "blank":
        # 规整题干空位为标准下划线，括号抽出答案仅在答案为空时补入
        content, extracted = blank_slots.normalize_blank_stem(content)
        answer = blank_slots.resolve_blank_answer(answer, extracted)

    order_row = conn.execute(
        "SELECT COALESCE(MAX(order_no), 0) AS max_no FROM questions WHERE deck_id = ? AND deleted_at IS NULL",
        (deck_id,),
    ).fetchone()
    order_no = order_row["max_no"]

    cur = conn.execute(
        """
        INSERT INTO questions (deck_id, type, content, answer, analysis, order_no, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, datetime('now','localtime'))
        """,
        (deck_id, body.type, content, answer, body.analysis.strip(), order_no + 1),
    )
    question_id = cur.lastrowid
    # 判断题也保留 A/B 选项记录（前端判断题不渲染字母选项）
    for opt in body.options:
        conn.execute(
            "INSERT INTO options (question_id, label, text) VALUES (?, ?, ?)",
            (question_id, opt.label.strip(), opt.text.strip()),
        )
    conn.commit()
    conn.close()
    return {"id": question_id}


# ---------- 答题与记录 ----------
@app.post("/api/questions/{question_id}/answer", dependencies=[Depends(auth.require_auth)])
def submit_answer(question_id: int, body: AnswerBody, current: dict = Depends(auth.require_auth)):
    """提交作答，返回判分结果与最新统计。记录归属当前做题人。"""
    conn = database.get_conn()
    if not _readable_question(conn, question_id, current["id"]):
        conn.close()
        raise HTTPException(status_code=404, detail="题目不存在")
    conn.close()
    try:
        return answer_service.record_answer(question_id, body.answer, current["id"])
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.post("/api/questions/{question_id}/grade-essay", dependencies=[Depends(auth.require_auth)])
def grade_essay(question_id: int, body: AnswerBody, current: dict = Depends(auth.require_auth)):
    """简答/论述 AI 批改：返回分数、得分要点、遗漏点与评语；仅当场展示，不写记录。"""
    conn = database.get_conn()
    q = _readable_question(conn, question_id, current["id"])
    if not q:
        conn.close()
        raise HTTPException(status_code=404, detail="题目不存在")
    result = llm_service.grade_essay(q["content"], q["answer"] or "", body.answer)
    conn.close()
    if result is None:
        return {
            "available": False, "score": None,
            "key_points": [], "missing": [],
            "comment": "AI 批改暂不可用，请稍后再试。",
        }
    return {"available": True, **result}


@app.post("/api/questions/{question_id}/favorite", dependencies=[Depends(auth.require_auth)])
def fav_question(question_id: int, current: dict = Depends(auth.require_auth)):
    """切换当前做题人对该题的收藏。"""
    conn = database.get_conn()
    if not _readable_question(conn, question_id, current["id"]):
        conn.close()
        raise HTTPException(status_code=404, detail="题目不存在")
    conn.close()
    return answer_service.toggle_favorite(question_id, current["id"])


@app.post("/api/questions/{question_id}/chop", dependencies=[Depends(auth.require_auth)])
def chop_question(question_id: int, current: dict = Depends(auth.require_auth)):
    """切换当前做题人对该题的斩题（自选重点攻克清单）。"""
    conn = database.get_conn()
    if not _readable_question(conn, question_id, current["id"]):
        conn.close()
        raise HTTPException(status_code=404, detail="题目不存在")
    conn.close()
    return answer_service.toggle_chop(question_id, current["id"])


@app.get("/api/decks/{deck_id}/sheet", dependencies=[Depends(auth.require_auth)])
def answer_sheet(deck_id: int, mode: str = "order", qtype: str = None, answer_dir: str = None, current: dict = Depends(auth.require_auth)):
    """答题卡：每题对错状态，用于成绩网格；记录按当前做题人隔离。

    与练习列表口径一致：顺序/随机主入口开启“已做题不显示”时，答题卡只列未做题；
    错题/收藏/斩题等子集入口不排除已做题。专项练习按题型(qtype)、判断方向(answer_dir)
    再过滤，保证答题卡只覆盖本轮练习范围。
    """
    conn = database.get_conn()
    if not _readable_deck(conn, deck_id, current["id"]):
        conn.close()
        raise HTTPException(status_code=404, detail="题库不存在")
    hide_done = _effective_deck_setting(conn, deck_id, current["id"], "hide_done") == "1"
    exclude_done = hide_done and mode in ("order", "random")
    sql = """
        SELECT q.id, r.last_result
        FROM questions q LEFT JOIN records r ON r.question_id = q.id AND r.user_id = ?
        WHERE q.deck_id = ? AND q.deleted_at IS NULL AND q.status='approved'
    """
    params: list = [current["id"], deck_id]
    if exclude_done:
        sql += " AND COALESCE(r.times, 0) <= 0"
    if qtype:
        sql += " AND q.type = ?"
        params.append(qtype)
    if answer_dir == "right":
        sql += " AND q.type = 'judge' AND q.answer = '对'"
    elif answer_dir == "wrong":
        sql += " AND q.type = 'judge' AND q.answer = '错'"
    sql += " ORDER BY q.order_no"
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return [{"id": r["id"], "last_result": r["last_result"]} for r in rows]


@app.get("/api/decks/{deck_id}/stats", dependencies=[Depends(auth.require_auth)])
def deck_stats(deck_id: int, current: dict = Depends(auth.require_auth)):
    """
    错题 / 收藏统计：错题总数、收藏总数，以及错题按题型分组数量。
    题型分组：single 单选 / multi 多选 / judge 判断 / essay 简答·论述。
    记录按当前做题人隔离。
    """
    conn = database.get_conn()
    if not _readable_deck(conn, deck_id, current["id"]):
        conn.close()
        raise HTTPException(status_code=404, detail="题库不存在")
    uid = current["id"]
    totals = conn.execute(
        """
        SELECT
            SUM(CASE WHEN r.is_wrong = 1 THEN 1 ELSE 0 END) AS wrong,
            SUM(CASE WHEN r.is_favorite = 1 THEN 1 ELSE 0 END) AS fav,
            SUM(CASE WHEN r.is_chop = 1 THEN 1 ELSE 0 END) AS chop
        FROM questions q LEFT JOIN records r ON r.question_id = q.id AND r.user_id = ?
        WHERE q.deck_id = ? AND q.deleted_at IS NULL AND q.status='approved'
        """,
        (uid, deck_id),
    ).fetchone()
    rows = conn.execute(
        """
        SELECT q.type, COUNT(*) AS n
        FROM questions q JOIN records r ON r.question_id = q.id AND r.user_id = ?
        WHERE q.deck_id = ? AND q.deleted_at IS NULL AND q.status='approved' AND r.is_wrong = 1
        GROUP BY q.type
        """,
        (uid, deck_id),
    ).fetchall()
    pending = conn.execute(
        """
        SELECT COUNT(*) AS n FROM questions
        WHERE deck_id = ? AND deleted_at IS NULL AND status='pending'
        """,
        (deck_id,),
    ).fetchone()
    conn.close()

    by_type = {t: 0 for t in QUESTION_TYPES}
    for r in rows:
        # 库里历史脏数据可能带未知/空题型，兜底归到 essay，避免分组取键 KeyError
        t = r["type"] if r["type"] in QUESTION_TYPES else "essay"
        by_type[t] = by_type.get(t, 0) + r["n"]
    return {
        "wrong_total": totals["wrong"] or 0,
        "favorite_total": totals["fav"] or 0,
        "chop_total": totals["chop"] or 0,
        "pending_total": pending["n"] or 0,
        "wrong_by_type": by_type,
    }


def reset_deck(deck_id: int, user_id: int):
    """重置当前用户在本套题的作答记录（清对错/次数/错题标记，保留收藏）。"""
    return answer_service.reset_deck_records(deck_id, user_id)


# ---------- 回收站（软删除：题库与单题，3 天内可恢复） ----------
TRASH_DAYS = 3  # 回收站保留天数，超期自动物理清除
TRASH_PURGE_INTERVAL_HOURS = 6  # 后台自动清理超期条目的间隔（小时）


def _trash_expired_clause() -> str:
    """过期判定：deleted_at 早于当前时间减去保留天数。"""
    return f"datetime('now','localtime','-{TRASH_DAYS} days')"


def _purge_expired_all(conn):
    """全局物理清除超过保留期的回收站条目；题库删除级联其题目/选项/记录。"""
    expired = _trash_expired_clause()
    conn.execute(
        f"""
        DELETE FROM decks WHERE deleted_at IS NOT NULL
        AND deleted_at < {expired}
        """
    )
    conn.execute(
        f"""
        DELETE FROM questions WHERE deleted_at IS NOT NULL
        AND deleted_at < {expired}
        AND deck_id IN (SELECT id FROM decks WHERE deleted_at IS NULL)
        """
    )


def _purge_expired(conn, uid: int):
    """按当前用户清理超期条目（保留原签名，内部走全局清理）。"""
    _purge_expired_all(conn)


def _trash_purge_loop():
    """后台守护线程：启动后先清一次，之后每隔固定间隔清理超期回收站条目。"""
    while True:
        try:
            conn = database.get_conn()
            try:
                _purge_expired_all(conn)
                conn.commit()
            finally:
                conn.close()
        except Exception:
            logging.exception("回收站定时清理失败")
        time.sleep(TRASH_PURGE_INTERVAL_HOURS * 3600)


def _owned_trash_deck(conn, deck_id: int, uid: int):
    """归属本人且在回收站的题库；否则 None。"""
    return conn.execute(
        "SELECT * FROM decks WHERE id=? AND owner_id=? AND deleted_at IS NOT NULL",
        (deck_id, uid),
    ).fetchone()


def _owned_trash_question(conn, question_id: int, uid: int):
    """归属本人且在回收站的题目（带所属题库 id/名）；否则 None。"""
    return conn.execute(
        """
        SELECT q.*, d.id AS d_id, d.name AS deck_name
        FROM questions q JOIN decks d ON q.deck_id = d.id
        WHERE q.id=? AND d.owner_id=? AND q.deleted_at IS NOT NULL
        """,
        (question_id, uid),
    ).fetchone()


@app.get("/api/trash", dependencies=[Depends(auth.require_auth)])
def list_trash(current: dict = Depends(auth.require_auth)):
    """回收站：已删除的整套题库 + 题库仍在但被删的单题；访问时先清理超期项。"""
    conn = database.get_conn()
    _purge_expired(conn, current["id"])
    decks = conn.execute(
        f"""
        SELECT d.id, d.name, d.source, d.deleted_at,
               CAST(MAX(0, ceil({TRASH_DAYS} - (julianday('now','localtime') - julianday(d.deleted_at)))) AS INTEGER) AS remaining_days,
               (SELECT COUNT(*) FROM questions q WHERE q.deck_id=d.id AND q.deleted_at IS NULL) AS question_count
        FROM decks d WHERE d.owner_id=? AND d.deleted_at IS NOT NULL
        ORDER BY d.deleted_at DESC
        """,
        (current["id"],),
    ).fetchall()
    questions = conn.execute(
        f"""
        SELECT q.id, q.content, q.deck_id, d.name AS deck_name, q.deleted_at,
               CAST(MAX(0, ceil({TRASH_DAYS} - (julianday('now','localtime') - julianday(q.deleted_at)))) AS INTEGER) AS remaining_days
        FROM questions q JOIN decks d ON q.deck_id=d.id
        WHERE d.owner_id=? AND q.deleted_at IS NOT NULL AND d.deleted_at IS NULL
        ORDER BY q.deleted_at DESC
        """,
        (current["id"],),
    ).fetchall()
    conn.close()
    return {"decks": [dict(r) for r in decks], "questions": [dict(r) for r in questions]}


@app.post("/api/trash/decks/{deck_id}/restore", dependencies=[Depends(auth.require_auth)])
def restore_trash_deck(deck_id: int, current: dict = Depends(auth.require_auth)):
    """恢复回收站中的整套题库（其题目与记录一并回到原题库）。"""
    conn = database.get_conn()
    deck = _owned_trash_deck(conn, deck_id, current["id"])
    if not deck:
        conn.close()
        raise HTTPException(status_code=404, detail="题库不存在")
    conn.execute("UPDATE decks SET deleted_at=NULL WHERE id=?", (deck_id,))
    conn.commit()
    conn.close()
    return {"ok": True}


@app.post("/api/trash/questions/{question_id}/restore", dependencies=[Depends(auth.require_auth)])
def restore_trash_question(question_id: int, current: dict = Depends(auth.require_auth)):
    """恢复回收站中的单题；若其所属题库也在回收站，连同题库一起恢复。"""
    conn = database.get_conn()
    q = _owned_trash_question(conn, question_id, current["id"])
    if not q:
        conn.close()
        raise HTTPException(status_code=404, detail="题目不存在")
    conn.execute("UPDATE decks SET deleted_at=NULL WHERE id=?", (q["d_id"],))
    conn.execute("UPDATE questions SET deleted_at=NULL, updated_at=datetime('now','localtime') WHERE id=?", (question_id,))
    conn.commit()
    conn.close()
    return {"ok": True}


@app.delete("/api/trash/decks/{deck_id}", dependencies=[Depends(auth.require_auth)])
def destroy_trash_deck(deck_id: int, current: dict = Depends(auth.require_auth)):
    """彻底删除回收站中的整套题库：物理删除，级联题目/选项/记录，不可再找回。"""
    conn = database.get_conn()
    deck = _owned_trash_deck(conn, deck_id, current["id"])
    if not deck:
        conn.close()
        raise HTTPException(status_code=404, detail="题库不存在")
    conn.execute("DELETE FROM decks WHERE id=?", (deck_id,))
    conn.commit()
    conn.close()
    return {"ok": True}


@app.delete("/api/trash/questions/{question_id}", dependencies=[Depends(auth.require_auth)])
def destroy_trash_question(question_id: int, current: dict = Depends(auth.require_auth)):
    """彻底删除回收站中的单题：物理删除，级联选项/记录，不可再找回。"""
    conn = database.get_conn()
    q = _owned_trash_question(conn, question_id, current["id"])
    if not q:
        conn.close()
        raise HTTPException(status_code=404, detail="题目不存在")
    image_path = q["image_path"]
    conn.execute("DELETE FROM questions WHERE id=?", (question_id,))
    conn.commit()
    conn.close()
    _delete_question_image(image_path)
    return {"ok": True}


@app.post("/api/trash/empty", dependencies=[Depends(auth.require_auth)])
def empty_trash(current: dict = Depends(auth.require_auth)):
    """清空当前用户回收站：物理删除全部已删题库与单题，不可再找回。"""
    conn = database.get_conn()
    trash_rows = conn.execute(
        """
        SELECT q.image_path FROM questions q
        JOIN decks d ON q.deck_id=d.id
        WHERE d.owner_id=? AND q.deleted_at IS NOT NULL
        """,
        (current["id"],),
    ).fetchall()
    conn.execute(
        """
        DELETE FROM questions WHERE deck_id IN (SELECT id FROM decks WHERE owner_id=?)
        AND deleted_at IS NOT NULL
        """,
        (current["id"],),
    )
    conn.execute(
        "DELETE FROM decks WHERE owner_id=? AND deleted_at IS NOT NULL",
        (current["id"],),
    )
    conn.commit()
    conn.close()
    for r in trash_rows:
        _delete_question_image(r["image_path"])
    return {"ok": True}


# 题库练习设置：按题库独立保存；键白名单与缺省值
DECK_SETTING_KEYS = {"auto_next", "shuffle_options", "sound", "wrong_remove_streak", "hide_done"}
DECK_SETTING_DEFAULTS = {"auto_next": "1", "shuffle_options": "1", "sound": "0", "wrong_remove_streak": "3", "hide_done": "0"}


def _effective_deck_setting(conn, deck_id: int, uid: int, key: str) -> str:
    """读取某题库对当前用户生效的设置值：默认值 < 题库配置 < 个人覆盖。"""
    value = DECK_SETTING_DEFAULTS.get(key)
    row = conn.execute(
        "SELECT value FROM deck_settings WHERE deck_id=? AND key=?", (deck_id, key)
    ).fetchone()
    if row:
        value = row["value"]
    row = conn.execute(
        "SELECT value FROM user_deck_settings WHERE user_id=? AND deck_id=? AND key=?",
        (uid, deck_id, key),
    ).fetchone()
    if row:
        value = row["value"]
    return value


@app.get("/api/decks/{deck_id}/settings", dependencies=[Depends(auth.require_auth)])
def get_deck_settings(deck_id: int, current: dict = Depends(auth.require_auth)):
    """读取某题库的练习设置（本人或好友公开题库可读）。

    合并优先级：默认值 < 题库主人配置(deck_settings) < 当前用户个人覆盖(user_deck_settings)。
    好友在他人题库上调的设置只对自己生效，读取时用个人覆盖盖住题库配置。
    """
    conn = database.get_conn()
    deck = _readable_deck(conn, deck_id, current["id"])
    if not deck:
        conn.close()
        raise HTTPException(status_code=404, detail="题库不存在")
    deck_rows = conn.execute(
        "SELECT key, value FROM deck_settings WHERE deck_id=?", (deck_id,)
    ).fetchall()
    user_rows = conn.execute(
        "SELECT key, value FROM user_deck_settings WHERE user_id=? AND deck_id=?",
        (current["id"], deck_id),
    ).fetchall()
    conn.close()
    data = dict(DECK_SETTING_DEFAULTS)
    for r in deck_rows:
        data[r["key"]] = r["value"]
    for r in user_rows:
        data[r["key"]] = r["value"]
    return data


@app.put("/api/decks/{deck_id}/settings", dependencies=[Depends(auth.require_auth)])
def save_deck_setting(deck_id: int, body: DeckSettingBody, current: dict = Depends(auth.require_auth)):
    """写入练习设置：题库主人写题库配置(deck_settings)；可读好友写到本人个人覆盖(user_deck_settings)，不改动题库。"""
    if body.key not in DECK_SETTING_KEYS:
        raise HTTPException(status_code=400, detail="不支持的设置项")
    conn = database.get_conn()
    deck = _readable_deck(conn, deck_id, current["id"])
    if not deck:
        conn.close()
        raise HTTPException(status_code=404, detail="题库不存在")
    value = body.value
    if body.key == "wrong_remove_streak":
        try:
            n = int(str(value).strip())
        except (TypeError, ValueError):
            n = 3
        value = str(max(0, min(10, n)))
    is_owner = deck["owner_id"] == current["id"]
    if is_owner:
        # 主人：写题库级配置，沿用原口径
        conn.execute(
            """
            INSERT INTO deck_settings(deck_id, key, value) VALUES(?, ?, ?)
            ON CONFLICT(deck_id, key) DO UPDATE SET value=excluded.value
            """,
            (deck_id, body.key, value),
        )
    else:
        # 好友：写入本人在该题库上的个人覆盖，隔离不污染主人题库与其他好友
        conn.execute(
            """
            INSERT INTO user_deck_settings(user_id, deck_id, key, value) VALUES(?, ?, ?, ?)
            ON CONFLICT(user_id, deck_id, key) DO UPDATE SET value=excluded.value
            """,
            (current["id"], deck_id, body.key, value),
        )
    conn.commit()
    conn.close()
    return {"ok": True, "scope": "owner" if is_owner else "user"}


# ---------- 设置 ----------
@app.get("/api/settings", dependencies=[Depends(auth.require_auth)])
def get_settings(current: dict = Depends(auth.require_auth)):
    # 内部敏感键不下发给前端
    private_keys = {"password_hash", "secret"}
    conn = database.get_conn()
    rows = conn.execute(
        "SELECT key, value FROM settings WHERE owner_id=?", (current["id"],)
    ).fetchall()
    conn.close()
    return {r["key"]: r["value"] for r in rows if r["key"] not in private_keys}


class SettingBody(BaseModel):
    key: str
    value: str


class ChangePwdBody(BaseModel):
    old_password: str
    new_password: str


@app.put("/api/settings", dependencies=[Depends(auth.require_auth)])
def save_setting(body: SettingBody, current: dict = Depends(auth.require_auth)):
    conn = database.get_conn()
    conn.execute(
        """
        INSERT INTO settings(owner_id, key, value) VALUES(?, ?, ?)
        ON CONFLICT(owner_id, key) DO UPDATE SET value=excluded.value
        """,
        (current["id"], body.key, body.value),
    )
    conn.commit()
    conn.close()
    return {"ok": True}


@app.put("/api/settings/password", dependencies=[Depends(auth.require_auth)])
def change_password(body: ChangePwdBody, current: dict = Depends(auth.require_auth)):
    """修改当前账号登录密码：先校验旧密码，通过后写入新密码哈希。"""
    try:
        auth.change_password(current["id"], body.old_password, body.new_password)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True}


# ---------- 个人资料（昵称 / 头像，普通用户需审批） ----------
class NicknameBody(BaseModel):
    nickname: str


# 名字（即登录名）允许：中文、字母、数字、下划线，长度 1–20
_NAME_RE = re.compile(r"^[一-龥A-Za-z0-9_]+$")


def _validate_name(name: str) -> str:
    """校验名字合法性，返回去首尾空格后的名字；不合法抛 400。"""
    n = (name or "").strip()
    if not n:
        raise HTTPException(status_code=400, detail="名字不能为空")
    if len(n) > 20:
        raise HTTPException(status_code=400, detail="名字不能超过 20 个字")
    if not _NAME_RE.match(n):
        raise HTTPException(status_code=400, detail="名字仅支持中文、字母、数字和下划线")
    return n


def _name_taken(conn, name: str, exclude_uid: int) -> bool:
    """名字是否已被其他账号占用（exclude_uid 排除本人）。"""
    r = conn.execute(
        "SELECT id FROM users WHERE username=? AND id<>?", (name, exclude_uid)
    ).fetchone()
    return r is not None


def _pending_request(conn, uid: int):
    """返回该用户最新一条待审批申请（头像/昵称），无则 None。"""
    return conn.execute(
        "SELECT * FROM profile_requests WHERE user_id=? AND status='pending' ORDER BY id DESC LIMIT 1",
        (uid,),
    ).fetchone()


def _clean_avatar_file(filename: str):
    """删除服务器上的旧头像文件（忽略默认空值与不存在文件）。"""
    if not filename:
        return
    path = UPLOAD_DIR / filename
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


@app.get("/api/profile", dependencies=[Depends(auth.require_auth)])
def get_profile(current: dict = Depends(auth.require_auth)):
    """当前用户资料：已生效昵称/头像 + 最新一条待审批申请。"""
    conn = database.get_conn()
    req = _pending_request(conn, current["id"])
    pending = None
    if req:
        pending = {
            "id": req["id"], "type": req["type"],
            "payload": req["payload"], "created_at": req["created_at"],
        }
    conn.close()
    return {
        "id": current["id"],
        "username": current["username"],
        "nickname": current["nickname"],
        "avatar": current["avatar"],
        "role": current["role"],
        "pending": pending,
    }


@app.post("/api/profile/avatar", dependencies=[Depends(auth.require_auth)])
async def upload_avatar(file: UploadFile = File(...), current: dict = Depends(auth.require_auth)):
    """上传头像：管理员直接生效；普通用户进入待审批，通过后才替换。"""
    ext = AVATAR_MIME.get(file.content_type or "")
    if not ext:
        raise HTTPException(status_code=400, detail="仅支持 JPG / PNG 图片")
    data = await file.read()
    if len(data) > AVATAR_MAX_BYTES:
        raise HTTPException(status_code=400, detail="头像图片不能超过 2MB")

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"avatar_{current['id']}_{os.urandom(4).hex()}.{ext}"
    (UPLOAD_DIR / filename).write_bytes(data)

    conn = database.get_conn()
    if auth.is_manager(current["role"]):
        old = current["avatar"]
        conn.execute("UPDATE users SET avatar=? WHERE id=?", (filename, current["id"]))
        conn.commit()
        conn.close()
        _clean_avatar_file(old)
        return {"ok": True, "avatar": filename, "pending": None}

    # 普通用户：同类型旧待审批申请覆盖，避免堆积
    conn.execute(
        "DELETE FROM profile_requests WHERE user_id=? AND type='avatar' AND status='pending'",
        (current["id"],),
    )
    conn.execute(
        "INSERT INTO profile_requests(user_id, type, payload, status) VALUES(?, 'avatar', ?, 'pending')",
        (current["id"], filename),
    )
    conn.commit()
    conn.close()
    return {"ok": True, "avatar": current["avatar"],
            "pending": {"type": "avatar", "payload": filename}}


@app.post("/api/profile/nickname", dependencies=[Depends(auth.require_auth)])
def apply_nickname(body: NicknameBody, current: dict = Depends(auth.require_auth)):
    """提交名字修改：管理员（总/子）直接生效；普通用户进入待审批。通过后名字即登录名。"""
    nickname = _validate_name(body.nickname)
    conn = database.get_conn()
    try:
        if _name_taken(conn, nickname, current["id"]):
            raise HTTPException(status_code=400, detail="该名字已被占用")
        if auth.is_manager(current["role"]):
            conn.execute(
                "UPDATE users SET nickname=?, username=? WHERE id=?",
                (nickname, nickname, current["id"]),
            )
            conn.commit()
            return {"ok": True, "nickname": nickname, "pending": None}
        conn.execute(
            "DELETE FROM profile_requests WHERE user_id=? AND type='nickname' AND status='pending'",
            (current["id"],),
        )
        conn.execute(
            "INSERT INTO profile_requests(user_id, type, payload, status) VALUES(?, 'nickname', ?, 'pending')",
            (current["id"], nickname),
        )
        conn.commit()
        return {"ok": True, "nickname": current["nickname"],
                "pending": {"type": "nickname", "payload": nickname}}
    finally:
        conn.close()


@app.get("/api/profile/requests", dependencies=[Depends(require_manager)])
def list_profile_requests(admin: dict = Depends(require_manager)):
    """列出全部待审批的头像/昵称申请（管理员）。"""
    conn = database.get_conn()
    rows = conn.execute(
        """
        SELECT r.id, r.user_id, r.type, r.payload, r.created_at,
               u.username, u.nickname, u.avatar
        FROM profile_requests r JOIN users u ON u.id=r.user_id
        WHERE r.status='pending'
        ORDER BY r.id
        """
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def _get_pending_request(conn, req_id: int):
    return conn.execute(
        "SELECT * FROM profile_requests WHERE id=? AND status='pending'", (req_id,)
    ).fetchone()


@app.post("/api/profile/requests/{req_id}/approve", dependencies=[Depends(require_manager)])
def approve_profile_request(req_id: int, admin: dict = Depends(require_manager)):
    """通过资料申请：把申请内容写入对应账号；头像生效时清理旧头像文件。"""
    conn = database.get_conn()
    req = _get_pending_request(conn, req_id)
    if not req:
        conn.close()
        raise HTTPException(status_code=404, detail="申请不存在或已处理")
    user = conn.execute("SELECT * FROM users WHERE id=?", (req["user_id"],)).fetchone()
    if req["type"] == "avatar":
        old = user["avatar"]
        conn.execute("UPDATE users SET avatar=? WHERE id=?", (req["payload"], req["user_id"]))
    else:
        new_name = _validate_name(req["payload"])
        if _name_taken(conn, new_name, req["user_id"]):
            conn.close()
            raise HTTPException(status_code=409, detail="新名字已被其他账号占用，无法通过")
        conn.execute(
            "UPDATE users SET nickname=?, username=? WHERE id=?",
            (new_name, new_name, req["user_id"]),
        )
    conn.execute(
        "UPDATE profile_requests SET status='approved', reviewer_id=?, reviewed_at=datetime('now','localtime') WHERE id=?",
        (admin["id"], req_id),
    )
    conn.commit()
    conn.close()
    if req["type"] == "avatar":
        _clean_avatar_file(old)
    return {"ok": True}


@app.post("/api/profile/requests/{req_id}/reject", dependencies=[Depends(require_manager)])
def reject_profile_request(req_id: int, admin: dict = Depends(require_manager)):
    """拒绝资料申请；被拒绝后用户可重新提交。拒绝的头像文件一并清理。"""
    conn = database.get_conn()
    req = _get_pending_request(conn, req_id)
    if not req:
        conn.close()
        raise HTTPException(status_code=404, detail="申请不存在或已处理")
    if req["type"] == "avatar":
        _clean_avatar_file(req["payload"])
    conn.execute(
        "UPDATE profile_requests SET status='rejected', reviewer_id=?, reviewed_at=datetime('now','localtime') WHERE id=?",
        (admin["id"], req_id),
    )
    conn.commit()
    conn.close()
    return {"ok": True}


# ---------- 好友关系与公开主页 ----------
PRIVACY_KEYS = ("show_progress", "show_last_active", "show_wrong_fav")


def _friend_id(conn, me: int, other: int):
    """判断 me 与 other 是否为好友，是则返回友谊行，否则 None。"""
    return conn.execute(
        "SELECT * FROM friendships WHERE (user_a=? AND user_b=?) OR (user_a=? AND user_b=?)",
        (me, other, other, me),
    ).fetchone()


def _privacy(conn, uid: int) -> dict:
    """读取用户分项隐私开关；未设置视为不对外展示。"""
    placeholders = ",".join("?" for _ in PRIVACY_KEYS)
    rows = conn.execute(
        f"SELECT key, value FROM settings WHERE owner_id=? AND key IN ({placeholders})",
        (uid, *PRIVACY_KEYS),
    ).fetchall()
    flags = {r["key"]: r["value"] == "1" for r in rows}
    return {k: flags.get(k, False) for k in PRIVACY_KEYS}


def _user_stats(conn, uid: int) -> dict:
    """汇总某用户做题量、正确率、最近活跃、错题与收藏数。"""
    row = conn.execute(
        """
        SELECT
          COALESCE(SUM(r.times),0) AS answered,
          ROUND(100.0*COALESCE(SUM(r.correct_times),0)/NULLIF(SUM(r.times),0),1) AS correct_rate,
          MAX(r.updated_at) AS last_active,
          SUM(CASE WHEN r.is_wrong=1 THEN 1 ELSE 0 END) AS wrong_count,
          SUM(CASE WHEN r.is_favorite=1 THEN 1 ELSE 0 END) AS fav_count
        FROM questions q JOIN decks d ON q.deck_id=d.id
        LEFT JOIN records r ON r.question_id=q.id AND r.user_id=?
        WHERE d.owner_id=? AND d.deleted_at IS NULL AND q.deleted_at IS NULL AND q.status='approved'
        """,
        (uid, uid),
    ).fetchone()
    return {
        "answered": row["answered"] or 0,
        "correct_rate": row["correct_rate"],
        "last_active": row["last_active"],
        "wrong_count": row["wrong_count"] or 0,
        "fav_count": row["fav_count"] or 0,
    }


def _stats_view(conn, uid: int, privacy: dict) -> dict:
    """按隐私开关组装对外可见的做题统计；关闭的项返回 None。题库套数/题量以公开题库为准，不在此受控。"""
    s = _user_stats(conn, uid)
    return {
        "answered": s["answered"] if privacy["show_progress"] else None,
        "correct_rate": s["correct_rate"] if privacy["show_progress"] else None,
        "last_active": s["last_active"] if privacy["show_last_active"] else None,
        "wrong_count": s["wrong_count"] if privacy["show_wrong_fav"] else None,
        "fav_count": s["fav_count"] if privacy["show_wrong_fav"] else None,
    }


def _public_decks(conn, uid: int) -> list:
    """该用户设为公开的题库（带题量）。"""
    rows = conn.execute(
        """
        SELECT d.id, d.name, d.source, d.updated_at,
               (SELECT COUNT(*) FROM questions q WHERE q.deck_id=d.id AND q.deleted_at IS NULL AND q.status='approved') AS question_count
        FROM decks d WHERE d.owner_id=? AND d.is_public=1 AND d.deleted_at IS NULL
        ORDER BY d.sort_order ASC, d.updated_at DESC
        """,
        (uid,),
    ).fetchall()
    return [dict(r) for r in rows]


def _public_deck_summary(conn, uid: int) -> dict:
    """该用户公开题库的套数与总题量（不受隐私开关约束，与主页公开题库一致）。"""
    row = conn.execute(
        """
        SELECT COUNT(*) AS deck_count,
               COALESCE(SUM((SELECT COUNT(*) FROM questions q WHERE q.deck_id=d.id AND q.deleted_at IS NULL AND q.status='approved')), 0) AS question_count
        FROM decks d WHERE d.owner_id=? AND d.is_public=1 AND d.deleted_at IS NULL
        """,
        (uid,),
    ).fetchone()
    return {"deck_count": row["deck_count"] or 0, "question_count": row["question_count"] or 0}


@app.get("/api/friends", dependencies=[Depends(auth.require_auth)])
def list_friends(current: dict = Depends(auth.require_auth)):
    """我的好友列表：资料 + 按对方隐私开关可见的统计。"""
    conn = database.get_conn()
    rows = conn.execute(
        "SELECT * FROM friendships WHERE user_a=? OR user_b=? ORDER BY created_at",
        (current["id"], current["id"]),
    ).fetchall()
    result = []
    for r in rows:
        other_id = r["user_b"] if r["user_a"] == current["id"] else r["user_a"]
        u = auth.get_user(other_id)
        if not u:
            continue
        privacy = _privacy(conn, other_id)
        result.append({
            "id": u["id"], "username": u["username"],
            "nickname": u["nickname"], "avatar": u["avatar"],
            "public_decks": _public_deck_summary(conn, other_id),
            "stats": _stats_view(conn, other_id, privacy),
        })
    conn.close()
    return result


@app.get("/api/friends/requests", dependencies=[Depends(auth.require_auth)])
def list_friend_requests(current: dict = Depends(auth.require_auth)):
    """发给我的待处理好友申请。"""
    conn = database.get_conn()
    rows = conn.execute(
        """
        SELECT r.id, r.from_user, r.created_at,
               u.username, u.nickname, u.avatar
        FROM friend_requests r JOIN users u ON u.id=r.from_user
        WHERE r.to_user=? AND r.status='pending'
        ORDER BY r.id
        """,
        (current["id"],),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


class FriendRequestBody(BaseModel):
    username: str


@app.post("/api/friends/request", dependencies=[Depends(auth.require_auth)])
def send_friend_request(body: FriendRequestBody, current: dict = Depends(auth.require_auth)):
    """按登录用户名精确搜索并发起好友申请。"""
    username = body.username.strip()
    if not username:
        raise HTTPException(status_code=400, detail="请输入对方名字")
    conn = database.get_conn()
    u = conn.execute("SELECT * FROM users WHERE (username=? OR nickname=?) AND status='active'", (username, username)).fetchone()
    if not u:
        conn.close()
        raise HTTPException(status_code=404, detail="未找到该用户")
    other_id = u["id"]
    if other_id == current["id"]:
        conn.close()
        raise HTTPException(status_code=400, detail="不能添加自己为好友")
    if _friend_id(conn, current["id"], other_id):
        conn.close()
        raise HTTPException(status_code=400, detail="你们已是好友")
    pending = conn.execute(
        "SELECT id FROM friend_requests WHERE status='pending' AND ((from_user=? AND to_user=?) OR (from_user=? AND to_user=?))",
        (current["id"], other_id, other_id, current["id"]),
    ).fetchone()
    if pending:
        conn.close()
        raise HTTPException(status_code=400, detail="已有待处理的好友申请")
    conn.execute(
        "INSERT INTO friend_requests(from_user, to_user, status) VALUES(?, ?, 'pending')",
        (current["id"], other_id),
    )
    conn.commit()
    conn.close()
    return {"ok": True, "message": "好友申请已发送"}


def _get_pending_friend_request(conn, req_id: int, me: int):
    """取待处理申请且必须是发给我的。"""
    return conn.execute(
        "SELECT * FROM friend_requests WHERE id=? AND status='pending' AND to_user=?",
        (req_id, me),
    ).fetchone()


@app.post("/api/friends/requests/{req_id}/approve", dependencies=[Depends(auth.require_auth)])
def approve_friend_request(req_id: int, current: dict = Depends(auth.require_auth)):
    """同意好友申请：写入双向友谊；反向待处理申请一并置为已同意。"""
    conn = database.get_conn()
    req = _get_pending_friend_request(conn, req_id, current["id"])
    if not req:
        conn.close()
        raise HTTPException(status_code=404, detail="申请不存在或已处理")
    a, b = sorted((req["from_user"], req["to_user"]))
    conn.execute("INSERT OR IGNORE INTO friendships(user_a, user_b) VALUES(?, ?)", (a, b))
    conn.execute(
        "UPDATE friend_requests SET status='approved', reviewer_id=?, reviewed_at=datetime('now','localtime') WHERE id=?",
        (current["id"], req_id),
    )
    conn.execute(
        "UPDATE friend_requests SET status='approved', reviewer_id=?, reviewed_at=datetime('now','localtime') WHERE status='pending' AND from_user=? AND to_user=?",
        (current["id"], current["id"], req["from_user"]),
    )
    conn.commit()
    conn.close()
    return {"ok": True}


@app.post("/api/friends/requests/{req_id}/reject", dependencies=[Depends(auth.require_auth)])
def reject_friend_request(req_id: int, current: dict = Depends(auth.require_auth)):
    """拒绝好友申请；对方可重新发起。"""
    conn = database.get_conn()
    req = _get_pending_friend_request(conn, req_id, current["id"])
    if not req:
        conn.close()
        raise HTTPException(status_code=404, detail="申请不存在或已处理")
    conn.execute(
        "UPDATE friend_requests SET status='rejected', reviewer_id=?, reviewed_at=datetime('now','localtime') WHERE id=?",
        (current["id"], req_id),
    )
    conn.commit()
    conn.close()
    return {"ok": True}


@app.delete("/api/friends/{uid}", dependencies=[Depends(auth.require_auth)])
def remove_friend(uid: int, current: dict = Depends(auth.require_auth)):
    """解除与某用户的好友关系。"""
    conn = database.get_conn()
    if not _friend_id(conn, current["id"], uid):
        conn.close()
        raise HTTPException(status_code=404, detail="你们不是好友")
    conn.execute(
        "DELETE FROM friendships WHERE (user_a=? AND user_b=?) OR (user_a=? AND user_b=?)",
        (current["id"], uid, uid, current["id"]),
    )
    conn.commit()
    conn.close()
    return {"ok": True}


@app.get("/api/users/{uid}/profile", dependencies=[Depends(auth.require_auth)])
def user_profile(uid: int, current: dict = Depends(auth.require_auth)):
    """对方公开主页：公开题库 + 按其隐私开关可见的统计。"""
    conn = database.get_conn()
    u = conn.execute("SELECT * FROM users WHERE id=? AND status='active'", (uid,)).fetchone()
    if not u:
        conn.close()
        raise HTTPException(status_code=404, detail="用户不存在")
    is_friend = _friend_id(conn, current["id"], uid) is not None
    privacy = _privacy(conn, uid)
    data = {
        "id": u["id"],
        "username": u["username"],
        "nickname": u["nickname"],
        "avatar": u["avatar"],
        "is_friend": is_friend,
        "public_decks": _public_deck_summary(conn, uid),
        "decks": _public_decks(conn, uid),
        "stats": _stats_view(conn, uid, privacy),
        "privacy": privacy,
    }
    conn.close()
    return data


class DeckVisibilityBody(BaseModel):
    is_public: bool


@app.put("/api/decks/{deck_id}/visibility", dependencies=[Depends(auth.require_auth)])
def set_deck_visibility(deck_id: int, body: DeckVisibilityBody, current: dict = Depends(auth.require_auth)):
    """切换题库对好友公开 / 私密，仅 owner 可改。"""
    conn = database.get_conn()
    deck = _owned_deck(conn, deck_id, current["id"])
    if not deck:
        conn.close()
        raise HTTPException(status_code=404, detail="题库不存在")
    conn.execute("UPDATE decks SET is_public=? WHERE id=?", (1 if body.is_public else 0, deck_id))
    conn.commit()
    conn.close()
    return {"ok": True, "is_public": bool(body.is_public)}


# ---------- 账号管理（仅管理员） ----------
class UserBody(BaseModel):
    username: str
    password: str
    role: str = "user"


class RoleBody(BaseModel):
    role: str


class ResetPwdBody(BaseModel):
    new_password: str


@app.get("/api/users", dependencies=[Depends(require_manager)])
def list_users(admin: dict = Depends(require_manager)):
    """列出全部账号。"""
    return auth.list_users()


@app.get("/api/users/pending", dependencies=[Depends(require_manager)])
def list_pending(admin: dict = Depends(require_manager)):
    """列出待审核账号（管理员审批用）。"""
    return auth.list_pending_users()


@app.post("/api/users/{uid}/approve", dependencies=[Depends(require_manager)])
def approve_user(uid: int, admin: dict = Depends(require_manager)):
    """通过审核：账号状态置为 active，之后即可登录。"""
    try:
        auth.approve_user(uid)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"ok": True}


@app.post("/api/users", dependencies=[Depends(require_manager)])
def add_user(body: UserBody, admin: dict = Depends(require_manager)):
    """新增账号（只能建普通用户），直接建号默认已通过审核；子管理员由总管理员在账号列表提拔。"""
    try:
        uid = auth.create_user(body.username, body.password, auth.ROLE_USER, status="active")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"id": uid, "username": body.username, "role": auth.ROLE_USER}


@app.delete("/api/users/{uid}", dependencies=[Depends(require_manager)])
def remove_user(uid: int, admin: dict = Depends(require_manager)):
    """删除账号；子管理员只能删普通用户，总管理员可删子管理员/普通用户；不能删自己或总管理员。"""
    if uid == admin["id"]:
        raise HTTPException(status_code=400, detail="不能删除当前登录账号")
    target = auth.get_user(uid)
    if not target:
        raise HTTPException(status_code=404, detail="账号不存在")
    if target["role"] == auth.ROLE_SUPER:
        raise HTTPException(status_code=403, detail="不能删除总管理员")
    # 子管理员只能删除普通用户，不可处置同级子管理员
    if admin["role"] == auth.ROLE_SUB and target["role"] != auth.ROLE_USER:
        raise HTTPException(status_code=403, detail="子管理员只能删除普通用户")
    try:
        auth.delete_user(uid)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"ok": True}


@app.put("/api/users/{uid}/role", dependencies=[Depends(require_super)])
def set_user_role(uid: int, body: RoleBody, admin: dict = Depends(require_super)):
    """总管理员提拔/取消子管理员；在 sub 与 user 间切换，不可改自己、不可设为 super。"""
    if uid == admin["id"]:
        raise HTTPException(status_code=400, detail="不能修改当前登录的总管理员账号")
    target = auth.get_user(uid)
    if not target:
        raise HTTPException(status_code=404, detail="账号不存在")
    if target["role"] == auth.ROLE_SUPER:
        raise HTTPException(status_code=403, detail="不能改动总管理员")
    try:
        auth.set_role(uid, body.role)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "role": body.role}


@app.put("/api/users/{uid}/password", dependencies=[Depends(require_super)])
def reset_user_password(uid: int, body: ResetPwdBody, admin: dict = Depends(require_super)):
    """总管理员重置某账号密码：只改密码哈希，账号头像/昵称/题库/好友/记录等资料保留。
    可重置子管理员与普通用户；不能重置自己，也不能改动另一个总管理员。"""
    if uid == admin["id"]:
        raise HTTPException(status_code=400, detail="不能重置当前登录的总管理员账号")
    target = auth.get_user(uid)
    if not target:
        raise HTTPException(status_code=404, detail="账号不存在")
    if target["role"] == auth.ROLE_SUPER:
        raise HTTPException(status_code=403, detail="不能改动总管理员")
    try:
        auth.set_password(uid, body.new_password)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True}


# ---------- 上传导入 ----------
IMPORT_SUFFIX = {".docx", ".xlsx", ".txt", ".pdf", ".jpg", ".jpeg", ".png", ".webp"}
IMPORT_IMAGE_SUFFIX = {".jpg", ".jpeg", ".png", ".webp"}
IMPORT_MAX_FILES = 50
IMPORT_IMAGE_MAX_BYTES = 10 * 1024 * 1024
IMPORT_DOC_MAX_BYTES = 20 * 1024 * 1024


@app.post("/api/import/files", dependencies=[Depends(auth.require_auth)])
async def upload_import_files(
    files: list[UploadFile] = File(...),
    deck_name: str = Form(""),
    deck_id: int | None = Form(None),
    current: dict = Depends(auth.require_auth),
):
    """多文件合并导入：Word/Excel/TXT/PDF/图片归入同一题库，新题先进入待确认。

    传 deck_id 时把新题追加进该已有题库（校验归属本人未删题库）；否则按题库名/文件名新建。
    """
    if not files:
        raise HTTPException(status_code=400, detail="请先选择要导入的文件")
    if len(files) > IMPORT_MAX_FILES:
        raise HTTPException(status_code=400, detail=f"一次最多导入 {IMPORT_MAX_FILES} 个文件，请分批导入")

    target_deck_id = None
    if deck_id is not None:
        conn = database.get_conn()
        row = conn.execute(
            "SELECT * FROM decks WHERE id=? AND owner_id=? AND deleted_at IS NULL",
            (deck_id, current["id"]),
        ).fetchone()
        conn.close()
        if not row:
            raise HTTPException(status_code=404, detail="题库不存在或无权操作")
        target_deck_id = row["id"]

    batch = time.strftime("%Y%m%d%H%M%S") + "_" + os.urandom(3).hex()
    img_dir = UPLOAD_DIR / "imports" / batch
    saved: list[dict] = []
    tmp_paths: list[str] = []
    try:
        for f in files:
            suffix = Path(f.filename or "").suffix.lower()
            if suffix not in IMPORT_SUFFIX:
                raise HTTPException(status_code=400, detail=f"暂不支持的文件类型：{suffix}")
            data = await f.read()
            limit = IMPORT_IMAGE_MAX_BYTES if suffix in IMPORT_IMAGE_SUFFIX else IMPORT_DOC_MAX_BYTES
            if len(data) > limit:
                raise HTTPException(status_code=400, detail=f"文件 {f.filename} 超过大小上限")

            if suffix in IMPORT_IMAGE_SUFFIX:
                img_dir.mkdir(parents=True, exist_ok=True)
                safe = re.sub(r"[^\w.\-一-龥]", "_", Path(f.filename).name)
                dest = img_dir / safe
                dest.write_bytes(data)
                # 生成压缩缩略图，供待确认/练习列表轻量展示；失败不阻断导入
                try:
                    thumb = img_dir / "thumbs" / f"{Path(safe).stem}.jpg"
                    _make_thumb(dest, thumb)
                except Exception:
                    logger.warning("缩略图生成失败：%s", safe)
                image_rel = f"/uploads/imports/{batch}/{safe}"
                saved.append({"path": str(dest), "source": f.filename, "image_rel": image_rel})
            else:
                with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                    tmp.write(data)
                    tmp_path = tmp.name
                tmp_paths.append(tmp_path)
                saved.append({"path": tmp_path, "source": f.filename, "image_rel": None})

        # OCR/解析是 CPU 密集操作，放进线程池执行，避免阻塞事件循环导致其他请求白屏
        result = await run_in_threadpool(
            importer.import_files, saved, current["id"],
            deck_name=deck_name.strip() or None,
            deck_id=target_deck_id,
        )
        return result
    finally:
        for p in tmp_paths:
            try:
                os.unlink(p)
            except OSError:
                pass


@app.post("/api/import", dependencies=[Depends(auth.require_auth)])
def upload_import(file: UploadFile = File(...), current: dict = Depends(auth.require_auth)):
    """兼容旧版：单文件上传 Word/Excel 题库并规则入库。"""
    suffix = Path(file.filename or "quiz.xlsx").suffix.lower()
    if suffix not in (".docx", ".xlsx"):
        raise HTTPException(status_code=400, detail="仅支持 Word(.docx) 与 Excel(.xlsx) 文件")
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(file.file.read())
        tmp_path = tmp.name
    try:
        result = importer.import_file(tmp_path, current["id"], source_name=file.filename)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"导入失败：{e}")
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
    return result


@app.get("/api/import/template.xlsx", dependencies=[Depends(auth.require_auth)])
def download_import_template():
    """下载 Excel 题库模板（含表头与两行示例）。"""
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "题库"
    ws.append(["题型", "题号", "题目（题干）", "选项A", "选项B", "选项C", "选项D", "答案", "解析"])
    ws.append(["单项选择题", "1", "示例：从待测物料中取得试样的根本目的是？",
               "数量最多的试样", "能代表平均组成的试样", "外观最好的试样", "便于保存的试样", "B", ""])
    ws.append(["填空题", "1", "示例：采样的目的是取得能代表原始物料____的试样。",
               "", "", "", "", "平均组成", ""])
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx")
    wb.save(tmp.name)
    tmp.close()
    return FileResponse(tmp.name, filename="题库模板.xlsx")


# ---------- 前端页面 ----------
app.mount("/uploads", StaticFiles(directory=str(UPLOAD_DIR)), name="uploads")
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "app" / "static")), name="static")


@app.get("/")
def index():
    # 前端为内联单页：禁用浏览器缓存，保证更新后手机/电脑都能拿到最新页面
    resp = FileResponse(str(BASE_DIR / "app" / "static" / "index.html"))
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp
