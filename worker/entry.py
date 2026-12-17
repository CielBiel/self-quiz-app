# -*- coding: utf-8 -*-
"""
Cloudflare Python Worker 入口（刷题站云端版 · 原生零依赖）。

设计说明：
- 不使用 FastAPI / Pydantic 等第三方包，仅依赖 Workers 自带 workers SDK 与 Python 标准库，
  避免 Pyodide 运行时缺少第三方模块而报 ModuleNotFoundError。
- 数据库：Cloudflare D1 绑定（binding 名 DB）；静态前端：Workers Static Assets 绑定（binding 名 ASSETS）。
- 接口路径 / 方法 / 请求体 / 响应字段与前端 app/static/index.html 的调用契约保持一致。
- 云端版暂不提供 Word 题库导入接口（multipart 解析在原生环境较繁琐，后续需要再补）。
"""
import json
from datetime import datetime, timezone
from urllib.parse import urlparse, parse_qs

from workers import WorkerEntrypoint, Response

import cloud_auth
from d1 import D1DB


# ---------- 响应辅助 ----------
def _json(data, status=200):
    return Response(
        json.dumps(data, ensure_ascii=False),
        status=status,
        headers={"content-type": "application/json; charset=utf-8"},
    )


def _err(detail, status):
    return _json({"detail": detail}, status)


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


# ---------- 题目组装 ----------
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


class Default(WorkerEntrypoint):
    # ---- 内部工具 ----
    def _db(self) -> D1DB:
        return D1DB(self.env.DB)

    @staticmethod
    def _get_header(headers, name: str):
        """兼容 FFI Headers 对象：优先 get，取不到再按下标取。"""
        try:
            return headers.get(name)
        except Exception:
            try:
                return headers[name]
            except Exception:
                return None

    async def _require_user(self, request, db: D1DB) -> bool:
        auth = self._get_header(request.headers, "authorization") or ""
        if not auth.startswith("Bearer "):
            return False
        token = auth.removeprefix("Bearer ").strip()
        return await cloud_auth.verify_token(db, token)

    @staticmethod
    async def _read_json(request) -> dict:
        try:
            body = await request.json()
            return body if isinstance(body, dict) else {}
        except Exception:
            return {}

    # ---- 路由分发 ----
    async def fetch(self, request):
        try:
            url = urlparse(request.url)
            path = url.path
            method = request.method
            db = self._db()

            # 健康检查（无需登录）
            if path == "/api/health" and method == "GET":
                return _json({"ok": True})

            # 登录（无需登录）
            if path == "/api/login" and method == "POST":
                return await self._handle_login(request, db)

            # 以下接口均需登录
            if not await self._require_user(request, db):
                return _err("登录已失效，请重新登录", 401)

            # 题库列表
            if path == "/api/decks" and method == "GET":
                return await self._handle_decks(db)

            # 错题 / 收藏统计
            if path.startswith("/api/decks/") and path.endswith("/stats") and method == "GET":
                deck_id = int(path.split("/")[3])
                return await self._handle_deck_stats(db, deck_id)

            # 题目列表（顺序 / 错题 / 收藏）
            if path.startswith("/api/decks/") and path.endswith("/questions") and method == "GET":
                deck_id = int(path.split("/")[3])
                mode = parse_qs(url.query).get("mode", ["order"])[0]
                return await self._handle_deck_questions(db, deck_id, mode)

            # 答题卡
            if path.startswith("/api/decks/") and path.endswith("/sheet") and method == "GET":
                deck_id = int(path.split("/")[3])
                return await self._handle_sheet(db, deck_id)

            # 单题查看 / 编辑 / 删除
            if path.startswith("/api/questions/"):
                qid = int(path.split("/")[3])
                if method == "GET":
                    return await self._handle_get_question(db, qid)
                if method == "PUT":
                    return await self._handle_update_question(request, db, qid)
                if method == "DELETE":
                    return await self._handle_delete_question(db, qid)

            # 提交作答
            if path.startswith("/api/questions/") and path.endswith("/answer") and method == "POST":
                qid = int(path.split("/")[3])
                return await self._handle_answer(request, db, qid)

            # 收藏 / 取消收藏
            if path.startswith("/api/questions/") and path.endswith("/favorite") and method == "POST":
                qid = int(path.split("/")[3])
                return await self._handle_favorite(db, qid)

            # 设置读取 / 保存
            if path == "/api/settings" and method == "GET":
                return await self._handle_get_settings(db)
            if path == "/api/settings" and method == "PUT":
                return await self._handle_put_settings(request, db)

            # 其余路径回源到静态前端单页
            return await self._serve_asset(path)
        except Exception as e:
            return _err(f"服务器内部错误：{e}", 500)

    # ---- 各业务处理器 ----
    async def _handle_login(self, request, db: D1DB):
        body = await self._read_json(request)
        await cloud_auth.ensure_defaults(db)
        if not await cloud_auth.verify_login(db, str(body.get("password", ""))):
            return _err("密码错误", 401)
        secret = await cloud_auth.get_secret(db)
        return _json({"token": cloud_auth.create_token(secret)})

    async def _handle_decks(self, db: D1DB):
        rows = await db.all(
            """
            SELECT d.id, d.name, d.source, d.updated_at,
                   (SELECT COUNT(*) FROM questions q WHERE q.deck_id = d.id) AS question_count
            FROM decks d ORDER BY d.updated_at DESC
            """
        )
        return _json([dict(r) for r in rows])

    async def _handle_deck_questions(self, db: D1DB, deck_id: int, mode: str):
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
        return _json([await _load_question(db, dict(r)) for r in rows])

    async def _handle_get_question(self, db: D1DB, qid: int):
        row = await db.first("SELECT * FROM questions WHERE id=?", qid)
        if not row:
            return _err("题目不存在", 404)
        return _json(await _load_question(db, row))

    async def _handle_update_question(self, request, db: D1DB, qid: int):
        body = await self._read_json(request)
        qtype = str(body.get("type", ""))
        if qtype not in ("single", "multi", "judge", "essay"):
            return _err("题型不合法", 400)
        exists = await db.first("SELECT id FROM questions WHERE id=?", qid)
        if not exists:
            return _err("题目不存在", 404)

        answer = str(body.get("answer", "")).strip()
        if qtype == "multi":
            answer = ",".join(sorted(set(ch for ch in answer if ch.isalpha())))

        await db.run(
            "UPDATE questions SET type=?, content=?, answer=?, analysis=? WHERE id=?",
            qtype, str(body.get("content", "")).strip(), answer,
            str(body.get("analysis", "")).strip(), qid,
        )
        await db.run("DELETE FROM options WHERE question_id=?", qid)
        for opt in body.get("options", []) or []:
            await db.run(
                "INSERT INTO options (question_id, label, text) VALUES (?, ?, ?)",
                qid, str(opt.get("label", "")).strip(), str(opt.get("text", "")).strip(),
            )
        return _json({"ok": True})

    async def _handle_delete_question(self, db: D1DB, qid: int):
        exists = await db.first("SELECT id FROM questions WHERE id=?", qid)
        if not exists:
            return _err("题目不存在", 404)
        # D1 外键级联不保证开启，这里显式清理选项与作答记录
        await db.run("DELETE FROM options WHERE question_id=?", qid)
        await db.run("DELETE FROM records WHERE question_id=?", qid)
        await db.run("DELETE FROM questions WHERE id=?", qid)
        return _json({"ok": True})

    async def _threshold(self, db: D1DB) -> int:
        row = await db.first("SELECT value FROM settings WHERE key='wrong_remove_streak'")
        raw = row["value"] if row else "3"
        try:
            n = int(str(raw).strip())
        except (TypeError, ValueError):
            return 3
        return max(0, min(10, n))

    async def _handle_answer(self, request, db: D1DB, qid: int):
        body = await self._read_json(request)
        q = await db.first("SELECT type, answer FROM questions WHERE id=?", qid)
        if not q:
            return _err("题目不存在", 404)

        correct = grade(q["type"], str(body.get("answer", "")), q["answer"])
        row = await db.first("SELECT * FROM records WHERE question_id=?", qid)

        times = (row["times"] if row else 0) + 1
        correct_times = (row["correct_times"] if row else 0)
        streak_old = row["streak"] if row else 0
        is_wrong_old = row["is_wrong"] if row else 0
        is_favorite = row["is_favorite"] if row else 0

        threshold = await self._threshold(db)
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
            qid, times, correct_times, streak, last_result, is_wrong, is_favorite, _now(),
        )

        accuracy = round(correct_times / times * 100, 1) if times else 0
        return _json({
            "correct": correct,
            "times": times,
            "correct_times": correct_times,
            "accuracy": accuracy,
            "streak": streak,
            "is_wrong": is_wrong,
            "removed": removed,
        })

    async def _handle_favorite(self, db: D1DB, qid: int):
        row = await db.first("SELECT is_favorite FROM records WHERE question_id=?", qid)
        fav = 0 if (row and row["is_favorite"]) else 1
        await db.run(
            """
            INSERT INTO records (question_id, is_favorite, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(question_id) DO UPDATE SET is_favorite=excluded.is_favorite
            """,
            qid, fav, _now(),
        )
        return _json({"is_favorite": fav})

    async def _handle_sheet(self, db: D1DB, deck_id: int):
        rows = await db.all(
            """
            SELECT q.id, r.last_result
            FROM questions q LEFT JOIN records r ON r.question_id = q.id
            WHERE q.deck_id = ? ORDER BY q.order_no
            """,
            deck_id,
        )
        return _json([{"id": r["id"], "last_result": r["last_result"]} for r in rows])

    async def _handle_deck_stats(self, db: D1DB, deck_id: int):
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
        totals = totals or {}
        by_type = {"single": 0, "multi": 0, "judge": 0, "essay": 0}
        for r in rows:
            by_type[r["type"]] = r["n"]
        return _json({
            "wrong_total": totals.get("wrong") or 0,
            "favorite_total": totals.get("fav") or 0,
            "wrong_by_type": by_type,
        })

    async def _handle_get_settings(self, db: D1DB):
        rows = await db.all("SELECT key, value FROM settings")
        private_keys = {"password_hash", "secret"}
        return _json({r["key"]: r["value"] for r in rows if r["key"] not in private_keys})

    async def _handle_put_settings(self, request, db: D1DB):
        body = await self._read_json(request)
        await db.run(
            "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            str(body.get("key", "")), str(body.get("value", "")),
        )
        return _json({"ok": True})

    # ---- 静态前端回源 ----
    async def _serve_asset(self, path: str):
        asset_url = "https://assets.local/" + path.lstrip("/")
        resp = await self.env.ASSETS.fetch(asset_url)
        body = await resp.text()
        try:
            headers = dict(resp.headers)
        except Exception:
            headers = {}
        return Response(body, status=resp.status, headers=headers)
