# -*- coding: utf-8 -*-
"""
数据库模块：负责 SQLite 连接、建表。
自用单用户场景，直接用 Python 内置 sqlite3，无需额外安装数据库服务。
"""
import sqlite3
from pathlib import Path

# 数据库文件放在工程根目录的 data 文件夹下
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)
DB_PATH = DATA_DIR / "quiz.db"


def get_conn() -> sqlite3.Connection:
    """获取一个数据库连接，开启外键约束，返回行以字典形式访问。"""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row            # 查询结果可按列名取值
    conn.execute("PRAGMA foreign_keys = ON")  # 开启外键级联删除
    return conn


def init_db() -> None:
    """首次运行时创建所有数据表（已存在则跳过）。"""
    conn = get_conn()
    cur = conn.cursor()

    # 题库表：一个科目/一套卷子对应一条
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS decks (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            name       TEXT NOT NULL,                 -- 题库名称
            source     TEXT,                        -- 来源文件名
            sort_order INTEGER DEFAULT 0,           -- 自定义排序序号，越小越靠前
            created_at TEXT DEFAULT (datetime('now','localtime')),
            updated_at TEXT DEFAULT (datetime('now','localtime'))
        )
        """
    )

    # 题目表：type 取值 single 单选 / multi 多选 / judge 判断 / essay 简答论述
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS questions (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            deck_id    INTEGER NOT NULL REFERENCES decks(id) ON DELETE CASCADE,
            type       TEXT NOT NULL,
            content    TEXT NOT NULL,               -- 题干
            answer     TEXT,                        -- 答案：单选字母；多选逗号分隔；判断 对/错；简答为参考答案
            analysis   TEXT,                        -- 解析（预留）
            note       TEXT DEFAULT '',             -- 个人笔记
            order_no   INTEGER DEFAULT 0,           -- 在题库内的题号顺序
            created_at TEXT DEFAULT (datetime('now','localtime'))
        )
        """
    )

    # 选项表：单选/多选的 A/B/C/D；判断、简答不写选项
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS options (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
            label       TEXT NOT NULL,             -- 选项标号 A/B/C/D
            text        TEXT NOT NULL
        )
        """
    )

    # 作答记录表：每道题累计一条，记录次数、对错、是否进错题本/收藏
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS records (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            question_id   INTEGER NOT NULL UNIQUE REFERENCES questions(id) ON DELETE CASCADE,
            times         INTEGER DEFAULT 0,       -- 累计作答次数
            correct_times INTEGER DEFAULT 0,       -- 累计答对次数
            streak        INTEGER DEFAULT 0,       -- 当前连续答对次数（答错清零，达到设置次数后自动移出错题本）
            last_result   TEXT,                    -- 最近一次结果 correct / wrong / none
            is_wrong      INTEGER DEFAULT 0,       -- 是否在错题本 0/1
            is_favorite   INTEGER DEFAULT 0,        -- 是否收藏 0/1
            updated_at    TEXT
        )
        """
    )

    # 设置表：键值对存放个人练习偏好（乱序、自动跳转、主题等）
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS settings (
            key   TEXT PRIMARY KEY,
            value TEXT
        )
        """
    )

    # ---- 旧库兼容迁移：老库 records 表没有 streak 列时补齐 ----
    columns = {row["name"] for row in cur.execute("PRAGMA table_info(records)").fetchall()}
    if "streak" not in columns:
        cur.execute("ALTER TABLE records ADD COLUMN streak INTEGER NOT NULL DEFAULT 0")

    # ---- 旧库兼容迁移：老库 decks 表没有 sort_order 列时补齐 ----
    deck_cols = {row["name"] for row in cur.execute("PRAGMA table_info(decks)").fetchall()}
    if "sort_order" not in deck_cols:
        cur.execute("ALTER TABLE decks ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0")

    # ---- 错题自动移出阈值的默认设置（仅在未设置过时写入，0 表示不移除）----
    cur.execute(
        "INSERT OR IGNORE INTO settings(key, value) VALUES('wrong_remove_streak', '3')"
    )

    conn.commit()
    conn.close()
