# -*- coding: utf-8 -*-
"""
自用刷题网站 · 后端入口（FastAPI）。
启动方式：
    cd quiz-app
    python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
"""
import tempfile
from pathlib import Path

from fastapi import FastAPI, Depends, HTTPException, UploadFile, File
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import database, auth, answer_service, importer

app = FastAPI(title="自用刷题工具", version="0.1.0")


# 启动时初始化数据库与默认密码
@app.on_event("startup")
def on_startup():
    database.init_db()
    auth.init_default_password()


# ---------- 数据模型 ----------
class LoginBody(BaseModel):
    password: str


class AnswerBody(BaseModel):
    answer: str


# ---------- 鉴权与健康检查 ----------
@app.get("/api/health")
def health():
    return {"ok": True}


@app.post("/api/login")
def login(body: LoginBody):
    if not auth.verify_login(body.password):
        raise HTTPException(status_code=401, detail="密码错误")
    return {"token": auth.create_token()}


# ---------- 题库 ----------
@app.get("/api/decks", dependencies=[Depends(auth.require_auth)])
def list_decks():
    """全部题库及题量。"""
    conn = database.get_conn()
    rows = conn.execute(
        """
        SELECT d.id, d.name, d.source, d.updated_at,
               (SELECT COUNT(*) FROM questions q WHERE q.deck_id = d.id) AS question_count
        FROM decks d ORDER BY d.updated_at DESC
        """
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def _load_question(q) -> dict:
    """把题目行 + 选项 + 记录状态组装成前端需要的字典。"""
    conn = database.get_conn()
    options = [
        dict(r) for r in conn.execute(
            "SELECT label, text FROM options WHERE question_id=? ORDER BY label", (q["id"],)
        )
    ]
    conn.close()
    return {
        "id": q["id"],
        "type": q["type"],
        "content": q["content"],
        "answer": q["answer"],
        "analysis": q["analysis"],
        "note": q["note"],
        "options": options,
        "record": {
            "times": q["times"] or 0,
            "correct_times": q["correct_times"] or 0,
            "last_result": q["last_result"],
            "is_wrong": q["is_wrong"] or 0,
            "is_favorite": q["is_favorite"] or 0,
        },
    }


@app.get("/api/decks/{deck_id}/questions", dependencies=[Depends(auth.require_auth)])
def list_questions(deck_id: int, mode: str = "order"):
    """
    某题库下的题目列表。
    mode: order 顺序 / wrong 错题 / favorite 收藏
    """
    sql = """
        SELECT q.*, r.times, r.correct_times, r.last_result, r.is_wrong, r.is_favorite
        FROM questions q LEFT JOIN records r ON r.question_id = q.id
        WHERE q.deck_id = ?
    """
    params: list = []
    if mode == "wrong":
        sql += " AND r.is_wrong = 1"
    elif mode == "favorite":
        sql += " AND r.is_favorite = 1"
    sql += " ORDER BY q.order_no"

    conn = database.get_conn()
    rows = conn.execute(sql, [deck_id] + params).fetchall()
    conn.close()
    return [_load_question(r) for r in rows]


@app.get("/api/questions/{question_id}", dependencies=[Depends(auth.require_auth)])
def get_question(question_id: int):
    """单题详情。"""
    conn = database.get_conn()
    q = conn.execute("SELECT * FROM questions WHERE id=?", (question_id,)).fetchone()
    conn.close()
    if not q:
        raise HTTPException(status_code=404, detail="题目不存在")
    return _load_question(q)


# ---------- 答题与记录 ----------
@app.post("/api/questions/{question_id}/answer", dependencies=[Depends(auth.require_auth)])
def submit_answer(question_id: int, body: AnswerBody):
    """提交作答，返回判分结果与最新统计。"""
    try:
        return answer_service.record_answer(question_id, body.answer)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.post("/api/questions/{question_id}/favorite", dependencies=[Depends(auth.require_auth)])
def fav_question(question_id: int):
    """切换收藏。"""
    return answer_service.toggle_favorite(question_id)


@app.get("/api/decks/{deck_id}/sheet", dependencies=[Depends(auth.require_auth)])
def answer_sheet(deck_id: int):
    """答题卡：每题对错状态，用于成绩网格。"""
    conn = database.get_conn()
    rows = conn.execute(
        """
        SELECT q.id, r.last_result
        FROM questions q LEFT JOIN records r ON r.question_id = q.id
        WHERE q.deck_id = ? ORDER BY q.order_no
        """,
        (deck_id,),
    ).fetchall()
    conn.close()
    return [{"id": r["id"], "last_result": r["last_result"]} for r in rows]


# ---------- 设置 ----------
@app.get("/api/settings", dependencies=[Depends(auth.require_auth)])
def get_settings():
    # 内部敏感键不下发给前端
    private_keys = {"password_hash", "secret"}
    conn = database.get_conn()
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    conn.close()
    return {r["key"]: r["value"] for r in rows if r["key"] not in private_keys}


class SettingBody(BaseModel):
    key: str
    value: str


@app.put("/api/settings", dependencies=[Depends(auth.require_auth)])
def save_setting(body: SettingBody):
    conn = database.get_conn()
    conn.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (body.key, body.value),
    )
    conn.commit()
    conn.close()
    return {"ok": True}


# ---------- 上传导入 ----------
@app.post("/api/import", dependencies=[Depends(auth.require_auth)])
async def upload_import(file: UploadFile = File(...)):
    """上传 Word 题库并解析入库。"""
    suffix = Path(file.filename or "quiz.docx").suffix
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(await file.read())
        tmp_path = tmp.name
    try:
        result = importer.import_docx(tmp_path)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"导入失败：{e}")
    return result


# ---------- 前端页面 ----------
app.mount("/static", StaticFiles(directory="app/static"), name="static")


@app.get("/")
def index():
    return FileResponse("app/static/index.html")
