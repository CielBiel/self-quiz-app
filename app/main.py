# -*- coding: utf-8 -*-
"""
自用刷题网站 · 后端入口（FastAPI）。
启动方式：
    cd quiz-app
    python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
"""
import socket
import tempfile
from pathlib import Path

from fastapi import FastAPI, Depends, HTTPException, UploadFile, File
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import database, auth, answer_service, importer

app = FastAPI(title="自用刷题工具", version="0.1.0")

# 工程根目录，用于定位静态文件，避免依赖启动时的工作目录
BASE_DIR = Path(__file__).resolve().parent.parent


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
    _print_access_urls()


# ---------- 数据模型 ----------
class LoginBody(BaseModel):
    username: str
    password: str


# 允许的题型：single 单选 / multi 多选 / judge 判断 / blank 填空 / calc 计算 / essay 简答·问答
QUESTION_TYPES = ("single", "multi", "judge", "blank", "calc", "essay")


class AnswerBody(BaseModel):
    answer: str


class DeckCreateBody(BaseModel):
    name: str


class DeckOrderBody(BaseModel):
    order: list[int]


class DeckRenameBody(BaseModel):
    name: str


class OptionIn(BaseModel):
    label: str
    text: str


class QuestionEditBody(BaseModel):
    type: str
    content: str
    answer: str = ""
    analysis: str = ""
    options: list[OptionIn] = []


# ---------- 鉴权与健康检查 ----------
@app.get("/api/health")
def health():
    return {"ok": True}


@app.post("/api/login")
def login(body: LoginBody):
    user = auth.verify_login(body.username, body.password)
    if not user:
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    if user["status"] != "active":
        raise HTTPException(status_code=403, detail="账号待审核，请联系管理员通过后再登录")
    return {"token": auth.create_token(user), "id": user["id"], "username": user["username"], "role": user["role"]}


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
    return {"id": current["id"], "username": current["username"], "role": current["role"]}


# ---------- 归属校验辅助 ----------
def _owned_deck(conn, deck_id: int, uid: int):
    """返回归属当前用户的题库；不属于则返回 None。"""
    return conn.execute(
        "SELECT * FROM decks WHERE id=? AND owner_id=?", (deck_id, uid)
    ).fetchone()


def _owned_question(conn, question_id: int, uid: int):
    """返回归属当前用户的题目（经所属题库校验）；不属于则返回 None。"""
    return conn.execute(
        """
        SELECT q.* FROM questions q JOIN decks d ON q.deck_id = d.id
        WHERE q.id=? AND d.owner_id=?
        """,
        (question_id, uid),
    ).fetchone()


def require_admin(current: dict = Depends(auth.require_auth)) -> dict:
    """管理员依赖：仅 role=admin 可继续，否则 403。"""
    if current["role"] != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可操作")
    return current


# ---------- 题库 ----------
@app.get("/api/decks", dependencies=[Depends(auth.require_auth)])
def list_decks(current: dict = Depends(auth.require_auth)):
    """当前账号名下的全部题库及题量。"""
    conn = database.get_conn()
    rows = conn.execute(
        """
        SELECT d.id, d.name, d.source, d.sort_order, d.updated_at,
               (SELECT COUNT(*) FROM questions q WHERE q.deck_id = d.id) AS question_count
        FROM decks d WHERE d.owner_id=?
        ORDER BY d.sort_order ASC, d.updated_at DESC
        """,
        (current["id"],),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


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
        "SELECT id FROM decks WHERE owner_id=?", (current["id"],)
    ).fetchall()}
    for idx, deck_id in enumerate(body.order):
        if deck_id in valid:
            conn.execute("UPDATE decks SET sort_order=? WHERE id=?", (idx, deck_id))
    conn.commit()
    conn.close()
    return {"ok": True}


@app.delete("/api/decks/{deck_id}", dependencies=[Depends(auth.require_auth)])
def delete_deck(deck_id: int, current: dict = Depends(auth.require_auth)):
    """删除整套题库：题目、选项、作答记录由外键级联删除，不可恢复。"""
    conn = database.get_conn()
    deck = _owned_deck(conn, deck_id, current["id"])
    if not deck:
        conn.close()
        raise HTTPException(status_code=404, detail="题库不存在")
    conn.execute("DELETE FROM decks WHERE id=?", (deck_id,))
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
        "SELECT id FROM decks WHERE owner_id=? AND name=? AND id<>?",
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
        "options": options,
        "record": {
            "times": _num("times"),
            "correct_times": _num("correct_times"),
            "streak": _num("streak"),
            "last_result": q["last_result"] if "last_result" in q.keys() else None,
            "is_wrong": _num("is_wrong"),
            "is_favorite": _num("is_favorite"),
        },
    }


@app.get("/api/decks/{deck_id}/questions", dependencies=[Depends(auth.require_auth)])
def list_questions(deck_id: int, mode: str = "order", current: dict = Depends(auth.require_auth)):
    """
    某题库下的题目列表。
    mode: order 顺序 / wrong 错题 / favorite 收藏
    """
    conn = database.get_conn()
    if not _owned_deck(conn, deck_id, current["id"]):
        conn.close()
        raise HTTPException(status_code=404, detail="题库不存在")

    sql = """
        SELECT q.*, r.times, r.correct_times, r.streak, r.last_result, r.is_wrong, r.is_favorite
        FROM questions q LEFT JOIN records r ON r.question_id = q.id
        WHERE q.deck_id = ?
    """
    params: list = []
    if mode == "wrong":
        sql += " AND r.is_wrong = 1"
    elif mode == "favorite":
        sql += " AND r.is_favorite = 1"
    sql += " ORDER BY q.order_no"

    rows = conn.execute(sql, [deck_id] + params).fetchall()
    conn.close()
    return [_load_question(r) for r in rows]


@app.get("/api/questions/{question_id}", dependencies=[Depends(auth.require_auth)])
def get_question(question_id: int, current: dict = Depends(auth.require_auth)):
    """单题详情。"""
    conn = database.get_conn()
    q = _owned_question(conn, question_id, current["id"])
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
    q = _owned_question(conn, question_id, current["id"])
    if not q:
        conn.close()
        raise HTTPException(status_code=404, detail="题目不存在")

    answer = body.answer.strip()
    if body.type == "multi":
        # 多选答案归一为字母去重、逗号分隔
        answer = ",".join(sorted(set(ch for ch in answer if ch.isalpha())))

    conn.execute(
        """
        UPDATE questions SET type=?, content=?, answer=?, analysis=? WHERE id=?
        """,
        (body.type, body.content.strip(), answer, body.analysis.strip(), question_id),
    )
    # 整体替换选项：先清旧选项，再写入新选项；判断题不写字母选项表
    conn.execute("DELETE FROM options WHERE question_id=?", (question_id,))
    if body.type != "judge":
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
    """删除整道题（选项、作答记录由外键级联删除）。"""
    conn = database.get_conn()
    q = _owned_question(conn, question_id, current["id"])
    if not q:
        conn.close()
        raise HTTPException(status_code=404, detail="题目不存在")
    conn.execute("DELETE FROM questions WHERE id=?", (question_id,))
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
        # 多选答案归一为字母去重、逗号分隔
        answer = ",".join(sorted(set(ch for ch in answer if ch.isalpha())))
    if body.type == "judge" and answer not in ("对", "错"):
        conn.close()
        raise HTTPException(status_code=400, detail="判断题答案须为 对/错")

    order_row = conn.execute(
        "SELECT COALESCE(MAX(order_no), 0) AS max_no FROM questions WHERE deck_id = ?",
        (deck_id,),
    ).fetchone()
    order_no = order_row["max_no"]

    cur = conn.execute(
        """
        INSERT INTO questions (deck_id, type, content, answer, analysis, order_no)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (deck_id, body.type, content, answer, body.analysis.strip(), order_no + 1),
    )
    question_id = cur.lastrowid
    # 判断题不写字母选项表（前端用对错按钮作答）
    if body.type != "judge":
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
    """提交作答，返回判分结果与最新统计。"""
    conn = database.get_conn()
    if not _owned_question(conn, question_id, current["id"]):
        conn.close()
        raise HTTPException(status_code=404, detail="题目不存在")
    conn.close()
    try:
        return answer_service.record_answer(question_id, body.answer, current["id"])
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.post("/api/questions/{question_id}/favorite", dependencies=[Depends(auth.require_auth)])
def fav_question(question_id: int, current: dict = Depends(auth.require_auth)):
    """切换收藏。"""
    conn = database.get_conn()
    if not _owned_question(conn, question_id, current["id"]):
        conn.close()
        raise HTTPException(status_code=404, detail="题目不存在")
    conn.close()
    return answer_service.toggle_favorite(question_id, current["id"])


@app.get("/api/decks/{deck_id}/sheet", dependencies=[Depends(auth.require_auth)])
def answer_sheet(deck_id: int, current: dict = Depends(auth.require_auth)):
    """答题卡：每题对错状态，用于成绩网格。"""
    conn = database.get_conn()
    if not _owned_deck(conn, deck_id, current["id"]):
        conn.close()
        raise HTTPException(status_code=404, detail="题库不存在")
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


@app.get("/api/decks/{deck_id}/stats", dependencies=[Depends(auth.require_auth)])
def deck_stats(deck_id: int, current: dict = Depends(auth.require_auth)):
    """
    错题 / 收藏统计：错题总数、收藏总数，以及错题按题型分组数量。
    题型分组：single 单选 / multi 多选 / judge 判断 / essay 简答·论述。
    """
    conn = database.get_conn()
    if not _owned_deck(conn, deck_id, current["id"]):
        conn.close()
        raise HTTPException(status_code=404, detail="题库不存在")
    totals = conn.execute(
        """
        SELECT
            SUM(CASE WHEN r.is_wrong = 1 THEN 1 ELSE 0 END) AS wrong,
            SUM(CASE WHEN r.is_favorite = 1 THEN 1 ELSE 0 END) AS fav
        FROM questions q LEFT JOIN records r ON r.question_id = q.id
        WHERE q.deck_id = ?
        """,
        (deck_id,),
    ).fetchone()
    rows = conn.execute(
        """
        SELECT q.type, COUNT(*) AS n
        FROM questions q JOIN records r ON r.question_id = q.id
        WHERE q.deck_id = ? AND r.is_wrong = 1
        GROUP BY q.type
        """,
        (deck_id,),
    ).fetchall()
    conn.close()

    by_type = {"single": 0, "multi": 0, "judge": 0, "blank": 0, "calc": 0, "essay": 0}
    for r in rows:
        by_type[r["type"]] = r["n"]
    return {
        "wrong_total": totals["wrong"] or 0,
        "favorite_total": totals["fav"] or 0,
        "wrong_by_type": by_type,
    }
def reset_deck(deck_id: int):
    """重置本套题作答记录（清对错/次数/错题标记，保留收藏），供“重新练习”使用。"""
    return answer_service.reset_deck_records(deck_id)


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


# ---------- 账号管理（仅管理员） ----------
class UserBody(BaseModel):
    username: str
    password: str
    role: str = "user"


@app.get("/api/users", dependencies=[Depends(require_admin)])
def list_users(admin: dict = Depends(require_admin)):
    """列出全部账号。"""
    return auth.list_users()


@app.get("/api/users/pending", dependencies=[Depends(require_admin)])
def list_pending(admin: dict = Depends(require_admin)):
    """列出待审核账号（管理员审批用）。"""
    return auth.list_pending_users()


@app.post("/api/users/{uid}/approve", dependencies=[Depends(require_admin)])
def approve_user(uid: int, admin: dict = Depends(require_admin)):
    """通过审核：账号状态置为 active，之后即可登录。"""
    try:
        auth.approve_user(uid)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"ok": True}


@app.post("/api/users", dependencies=[Depends(require_admin)])
def add_user(body: UserBody, admin: dict = Depends(require_admin)):
    """新增一个账号（普通用户或管理员），管理员直接建号默认已通过审核。"""
    role = body.role if body.role in ("admin", "user") else "user"
    try:
        uid = auth.create_user(body.username, body.password, role, status="active")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"id": uid, "username": body.username, "role": role}


@app.delete("/api/users/{uid}", dependencies=[Depends(require_admin)])
def remove_user(uid: int, admin: dict = Depends(require_admin)):
    """删除账号（拒绝注册申请等同删除记录）；其下题库、题目、记录由外键级联清除。不能删除当前管理员。"""
    if uid == admin["id"]:
        raise HTTPException(status_code=400, detail="不能删除当前登录的管理员账号")
    try:
        auth.delete_user(uid)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"ok": True}


# ---------- 上传导入 ----------
@app.post("/api/import", dependencies=[Depends(auth.require_auth)])
async def upload_import(file: UploadFile = File(...), current: dict = Depends(auth.require_auth)):
    """上传 Word/Excel 题库并解析入库（同名文档只补新增题），归属当前账号。"""
    suffix = Path(file.filename or "quiz.xlsx").suffix.lower()
    if suffix not in (".docx", ".xlsx"):
        raise HTTPException(status_code=400, detail="仅支持 Word(.docx) 与 Excel(.xlsx) 文件")
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(await file.read())
        tmp_path = tmp.name
    try:
        result = importer.import_file(tmp_path, current["id"], source_name=file.filename)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"导入失败：{e}")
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
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "app" / "static")), name="static")


@app.get("/")
def index():
    # 前端为内联单页：禁用浏览器缓存，保证更新后手机/电脑都能拿到最新页面
    resp = FileResponse(str(BASE_DIR / "app" / "static" / "index.html"))
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp
