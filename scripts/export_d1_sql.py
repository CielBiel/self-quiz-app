# -*- coding: utf-8 -*-
"""
把本地 SQLite 题库导出为 Cloudflare D1 可执行的种子 SQL。
- 只迁移题库（decks / questions / options）；做题记录、收藏、密码哈希不导出，云端从零开始。
- 用法：python scripts/export_d1_sql.py
- 产物：worker/seed.sql，再用 `wrangler d1 execute quiz-db --file=worker/seed.sql` 灌入 D1。
"""
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "data" / "quiz.db"
OUT_PATH = BASE_DIR / "worker" / "seed.sql"


def sql_str(value) -> str:
    """转成 SQL 字符串字面量；NULL 单独处理。"""
    if value is None:
        return "NULL"
    return "'" + str(value).replace("'", "''") + "'"


def main() -> None:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    lines = ["-- 自动生成：本地题库种子数据（不含做题记录与敏感设置）", ""]

    decks = conn.execute("SELECT id, name, source, created_at, updated_at FROM decks ORDER BY id").fetchall()
    for d in decks:
        lines.append(
            "INSERT INTO decks(id, name, source, created_at, updated_at) VALUES "
            f"({d['id']}, {sql_str(d['name'])}, {sql_str(d['source'])}, "
            f"{sql_str(d['created_at'])}, {sql_str(d['updated_at'])});"
        )

    questions = conn.execute(
        "SELECT id, deck_id, type, content, answer, analysis, note, order_no, created_at "
        "FROM questions ORDER BY order_no"
    ).fetchall()
    for q in questions:
        lines.append(
            "INSERT INTO questions(id, deck_id, type, content, answer, analysis, note, order_no, created_at) VALUES "
            f"({q['id']}, {q['deck_id']}, {sql_str(q['type'])}, {sql_str(q['content'])}, "
            f"{sql_str(q['answer'])}, {sql_str(q['analysis'])}, {sql_str(q['note'])}, "
            f"{q['order_no']}, {sql_str(q['created_at'])});"
        )

    options = conn.execute(
        "SELECT id, question_id, label, text FROM options ORDER BY question_id, label"
    ).fetchall()
    for o in options:
        lines.append(
            "INSERT INTO options(id, question_id, label, text) VALUES "
            f"({o['id']}, {o['question_id']}, {sql_str(o['label'])}, {sql_str(o['text'])});"
        )

    conn.close()
    OUT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"已导出 {len(decks)} 套题库、{len(questions)} 题、{len(options)} 个选项 -> {OUT_PATH}")


if __name__ == "__main__":
    main()
