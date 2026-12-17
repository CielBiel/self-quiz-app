# -*- coding: utf-8 -*-
"""
Cloudflare Python Worker 入口（刷题站云端版）。
- 后端框架：FastAPI（ASGI 接入 Python Workers 运行时）。
- 数据库：Cloudflare D1 绑定（binding 名 DB），不再使用本地 SQLite 文件。
- 静态前端：Workers Static Assets（binding 名 ASSETS），未命中 API 的路径回源到前端单页。

本地开发：uv run pywrangler dev
线上部署：wrangler.jsonc 中填好 D1 database_id 后，经 GitHub 连接自动构建或 pywrangler deploy。
"""
from datetime import datetime, timezone

from fastapi import FastAPI, Depends, HTTPException, Header, Request, UploadFile, File
from fastapi.responses import Response
from pydantic import BaseModel

from workers import asgi

import cloud_auth
import cloud_docx
import cloud_parser
from d1 import D1DB

app = FastAPI(title="自用刷题工具（Cloudflare 版）")


# ---------- 依赖：取数据库绑定 / 登录校验 ----------
async def get_db(request: Request) -> D1DB:
    return D1DB(request.scope["env"].DB)


async def require_auth(
    request: Request,
    authorization: str = Header(default=""),
    db: D1DB = Depends(get_db),
) -> D1DB:
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="未登录")
    token = authorization.removeprefix("Bearer ").strip()
    if not await cloud_auth.verify_token(db, token):
        raise HTTPException(status_code=401, detail="登录已失效，请重新登录")
    return db


# ---------- 数据模型 ----------
class LoginBody(BaseModel):
    password: str


class AnswerBody(BaseModel):
    answer: str


class OptionIn(BaseModel):
    label: str
    text: str


class QuestionEditBody(BaseModel):
    type: str
    content: str
    answer: str = ""
    analysis: str = ""
    options: list[OptionIn] = []


class SettingBody(BaseModel):
    key: str
    value: str


# ---------- 判分纯逻辑（与本地 answer_service.grade 一致） ----------
def grade(qtype: str, user_answer: str, correct_answer: str):
    if qtype == "essay":
        return None
    user = (user_answer or "").strip()
    correct = (correct_answer or "").strip()
    if qtype == "multi":
        return set(ch for ch in user if ch.isalpha()) == set(ch for ch in correct if ch.isalpha())
    return user.replace(" ", "") == correct.replace(" ", "")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------- 鉴权与健康检查 ----------
@app.get("/api/health")
async def health():
    return {"ok": True}


@app.post("/api/login")
async def login(body: LoginBody, db: D1DB = Depends(get_db)):
    await cloud_auth.ensure_defaults(db)
    if not await cloud_auth.verify_login(db, body.password):
        raise HTTPException(status_code=401, detail="密码错误")
    secret = await cloud_auth.get_secret(db)
    return {"token": cloud_auth.create_token(secret)}


# ---------- 题库 ----------
@app.get("/api/decks",)
async def list_decks(db: D1DB = Depends(require_auth)):
    rows = await db.all(
        """
        SELECT d.id, d.name, d.source, d.updated_at,
               (SELECT COUNT(*) FROM questions q WHERE q.deck_id = d.id) AS question_count
        FROM decks d ORDER BY d.updated_at DESC
        """
    )
    return [dict(r) for r in rows]


async def _load_question(db: D1DB, q: dict) -> dict:
    options = await db.all(
        "SELECT label, text FROM options WHERE question_id=? ORDER BY label", q["id"]
    )

    def _num(key):
        return q[key] if key in q.keys() else 0

    return {
        "id": q["id"],
        "type": q["type"],
        "content": q["content"],
        "answer": q["answer"],
        "analysis": q["analysis"],
        "note": q["note"],
        "options": [dict(o) for o in options],
        "record": {
            "times": _num("times"),
            "correct_times": _num("correct_times"),
            "streak": _num("streak"),
            "last_result": q["last_result"] if "last_result" in q.keys() else None,
            "is_wrong": _num("is_wrong"),
            "is_favorite": _num("is_favorite"),
        },
    }


@app.get("/api/decks/{deck_id}/questions",)
async def list_questions(deck_id: int, mode: str = "order", db: D1DB = Depends(require_auth)):
    sql = """
        SELECT q.*, r.times, r.correct_times, r.streak, r.last_result, r.is_wrong, r.is_favorite
        FROM questions q LEFT JOIN records r ON r.question_id = q.id
        WHERE q.deck_id = ?
    """
    params: list = [deck_id]
    if mode == "wrong":
        sql += " AND r.is_wrong = 1"
    elif mode == "favorite":
        sql += " AND r.is_favorite = 1"
    sql += " ORDER BY q.order_no"
    rows = await db.all(sql, *params)
    return [await _load_question(db, dict(r)) for r in rows]


@app.get("/api/questions/{question_id}",)
async def get_question(question_id: int, db: D1DB = Depends(require_auth)):
    row = await db.first("SELECT * FROM questions WHERE id=?", question_id)
    if not row:
        raise HTTPException(status_code=404, detail="题目不存在")
    return await _load_question(db, row)


@app.put("/api/questions/{question_id}",)
async def update_question(question_id: int, body: QuestionEditBody, db: D1DB = Depends(require_auth)):
    if body.type not in ("single", "multi", "judge", "essay"):
        raise HTTPException(status_code=400, detail="题型不合法")
    exists = await db.first("SELECT id FROM questions WHERE id=?", question_id)
    if not exists:
        raise HTTPException(status_code=404, detail="题目不存在")

    answer = body.answer.strip()
    if body.type == "multi":
        answer = ",".join(sorted(set(ch for ch in answer if ch.isalpha())))

    await db.run(
        "UPDATE questions SET type=?, content=?, answer=?, analysis=? WHERE id=?",
        body.type, body.content.strip(), answer, body.analysis.strip(), question_id,
    )
    await db.run("DELETE FROM options WHERE question_id=?", question_id)
    for opt in body.options:
        await db.run(
            "INSERT INTO options (question_id, label, text) VALUES (?, ?, ?)",
            question_id, opt.label.strip(), opt.text.strip(),
        )
    return {"ok": True}


@app.delete("/api/questions/{question_id}",)
async def delete_question(question_id: int, db: D1DB = Depends(require_auth)):
    exists = await db.first("SELECT id FROM questions WHERE id=?", question_id)
    if not exists:
        raise HTTPException(status_code=404, detail="题目不存在")
    # D1 外键级联不保证开启，这里显式清理选项与作答记录
    await db.run("DELETE FROM options WHERE question_id=?", question_id)
    await db.run("DELETE FROM records WHERE question_id=?", question_id)
    await db.run("DELETE FROM questions WHERE id=?", question_id)
    return {"ok": True}


# ---------- 答题与记录 ----------
async def _threshold(db: D1DB) -> int:
    row = await db.first("SELECT value FROM settings WHERE key='wrong_remove_streak'")
    raw = row["value"] if row else "3"
    try:
        n = int(str(raw).strip())
    except (TypeError, ValueError):
        return 3
    return max(0, min(10, n))


@app.post("/api/questions/{question_id}/answer",)
async def submit_answer(question_id: int, body: AnswerBody, db: D1DB = Depends(require_auth)):
    q = await db.first("SELECT type, answer FROM questions WHERE id=?", question_id)
    if not q:
        raise HTTPException(status_code=404, detail="题目不存在")

    correct = grade(q["type"], body.answer, q["answer"])
    row = await db.first("SELECT * FROM records WHERE question_id=?", question_id)

    times = (row["times"] if row else 0) + 1
    correct_times = (row["correct_times"] if row else 0)
    streak_old = row["streak"] if row else 0
    is_wrong_old = row["is_wrong"] if row else 0
    is_favorite = row["is_favorite"] if row else 0

    threshold = await _threshold(db)
    removed = False

    if correct is True:
        streak = streak_old + 1
        correct_times += 1
        if is_wrong_old == 1 and threshold > 0 and streak >= threshold:
            is_wrong = 0
            removed = True
        else:
            is_wrong = is_wrong_old
        last_result = "correct"
    elif correct is False:
        streak = 0
        is_wrong = 1
        last_result = "wrong"
    else:
        streak = streak_old
        is_wrong = is_wrong_old
        last_result = "none"

    await db.run(
        """
        INSERT INTO records (question_id, times, correct_times, streak, last_result, is_wrong, is_favorite, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(question_id) DO UPDATE SET
            times=excluded.times, correct_times=excluded.correct_times, streak=excluded.streak,
            last_result=excluded.last_result, is_wrong=excluded.is_wrong,
            is_favorite=excluded.is_favorite, updated_at=excluded.updated_at
        """,
        question_id, times, correct_times, streak, last_result, is_wrong, is_favorite, _now(),
    )

    accuracy = round(correct_times / times * 100, 1) if times else 0
    return {
        "correct": correct,
        "times": times,
        "correct_times": correct_times,
        "accuracy": accuracy,
        "streak": streak,
        "is_wrong": is_wrong,
        "removed": removed,
    }


@app.post("/api/questions/{question_id}/favorite",)
async def fav_question(question_id: int, db: D1DB = Depends(require_auth)):
    row = await db.first("SELECT is_favorite FROM records WHERE question_id=?", question_id)
    fav = 0 if (row and row["is_favorite"]) else 1
    await db.run(
        """
        INSERT INTO records (question_id, is_favorite, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(question_id) DO UPDATE SET is_favorite=excluded.is_favorite
        """,
        question_id, fav, _now(),
    )
    return {"is_favorite": fav}


@app.get("/api/decks/{deck_id}/sheet",)
async def answer_sheet(deck_id: int, db: D1DB = Depends(require_auth)):
    rows = await db.all(
        """
        SELECT q.id, r.last_result
        FROM questions q LEFT JOIN records r ON r.question_id = q.id
        WHERE q.deck_id = ? ORDER BY q.order_no
        """,
        deck_id,
    )
    return [{"id": r["id"], "last_result": r["last_result"]} for r in rows]


@app.get("/api/decks/{deck_id}/stats",)
async def deck_stats(deck_id: int, db: D1DB = Depends(require_auth)):
    totals = await db.first(
        """
        SELECT
            SUM(CASE WHEN r.is_wrong = 1 THEN 1 ELSE 0 END) AS wrong,
            SUM(CASE WHEN r.is_favorite = 1 THEN 1 ELSE 0 END) AS fav
        FROM questions q LEFT JOIN records r ON r.question_id = q.id
        WHERE q.deck_id = ?
        """,
        deck_id,
    )
    rows = await db.all(
        """
        SELECT q.type, COUNT(*) AS n
        FROM questions q JOIN records r ON r.question_id = q.id
        WHERE q.deck_id = ? AND r.is_wrong = 1
        GROUP BY q.type
        """,
        deck_id,
    )
    by_type = {"single": 0, "multi": 0, "judge": 0, "essay": 0}
    for r in rows:
        by_type[r["type"]] = r["n"]
    return {
        "wrong_total": totals["wrong"] or 0,
        "favorite_total": totals["fav"] or 0,
        "wrong_by_type": by_type,
    }


# ---------- 设置 ----------
@app.get("/api/settings",)
async def get_settings(db: D1DB = Depends(require_auth)):
    private_keys = {"password_hash", "secret"}
    rows = await db.all("SELECT key, value FROM settings")
    return {r["key"]: r["value"] for r in rows if r["key"] not in private_keys}


@app.put("/api/settings",)
async def save_setting(body: SettingBody, db: D1DB = Depends(require_auth)):
    await db.run(
        "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        body.key, body.value,
    )
    return {"ok": True}


# ---------- 上传导入（云端：标准库解析 docx，不依赖 python-docx） ----------
@app.post("/api/import",)
async def upload_import(file: UploadFile = File(...), db: D1DB = Depends(require_auth)):
    data = await file.read()
    try:
        paragraphs = cloud_docx.paragraphs_from_docx(data)
        items, warnings = cloud_parser.parse_paragraphs(paragraphs)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"解析失败：{e}")

    source = file.filename or "quiz.docx"
    name = source.rsplit(".", 1)[0]
    deck_row = await db.first("SELECT id FROM decks ORDER BY id LIMIT 1")
    if deck_row:
        deck_id = deck_row["id"]
    else:
        meta = await db.run("INSERT INTO decks(name, source) VALUES(?, ?)", name, source)
        deck_id = meta["last_row_id"]

    imported = 0
    skipped = 0
    order_row = await db.first("SELECT COALESCE(MAX(order_no), 0) AS m FROM questions WHERE deck_id=?", deck_id)
    order_no = order_row["m"] if order_row else 0

    for it in items:
        if it["content"]:
            dup = await db.first(
                "SELECT 1 FROM questions WHERE deck_id=? AND content=?", deck_id, it["content"]
            )
            if dup:
                skipped += 1
                continue
        order_no += 1
        qmeta = await db.run(
            "INSERT INTO questions (deck_id, type, content, answer, analysis, order_no) VALUES (?, ?, ?, ?, ?, ?)",
            deck_id, it["type"], it["content"], it["answer"], it["analysis"], order_no,
        )
        question_id = qmeta["last_row_id"]
        for opt in it["options"]:
            await db.run(
                "INSERT INTO options (question_id, label, text) VALUES (?, ?, ?)",
                question_id, opt["label"], opt["text"],
            )
        imported += 1

    return {
        "deck_id": deck_id,
        "name": name,
        "parsed": len(items),
        "imported": imported,
        "skipped_duplicate": skipped,
        "warnings": warnings,
    }


# ---------- 静态前端：未命中 API 的路径回源到 ASSETS 绑定 ----------
@app.get("/{path:path}")
async def frontend(path: str, request: Request):
    env = request.scope["env"]
    asset_url = f"https://assets.local/{path}"
    resp = await env.ASSETS.fetch(asset_url)
    body = await resp.bytes()
    return Response(content=body, status_code=resp.status, headers=dict(resp.headers))


# ASGI 入口：Python Workers 运行时挂载 FastAPI 应用
Default = asgi.entrypoint(app)
