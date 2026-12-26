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

    # 用户表：每个账号独立空间，role 取 admin（管理员）/ user（普通用户）
    # status 取 pending（待管理员审核）/ active（审核通过，可正常登录）
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            username     TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            role         TEXT NOT NULL DEFAULT 'user',
            status       TEXT NOT NULL DEFAULT 'active',
            nickname     TEXT NOT NULL DEFAULT '',    -- 显示昵称（可重复，不用于登录）
            avatar       TEXT NOT NULL DEFAULT '',    -- 头像文件名（存 uploads 目录，空为默认占位）
            created_at   TEXT DEFAULT (datetime('now','localtime'))
        )
        """
    )

    # 题库表：一个科目/一套卷子对应一条，owner_id 归属哪个账号
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS decks (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id   INTEGER REFERENCES users(id) ON DELETE CASCADE,
            name       TEXT NOT NULL,                 -- 题库名称
            source     TEXT,                        -- 来源文件名
            sort_order INTEGER DEFAULT 0,           -- 自定义排序序号，越小越靠前
            is_public  INTEGER NOT NULL DEFAULT 0,  -- 是否对好友公开 0 私密 / 1 公开
            deleted_at TEXT,                        -- 回收站软删除时间戳，NULL 表示正常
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
            deleted_at TEXT,                        -- 回收站软删除时间戳，NULL 表示正常
            status     TEXT NOT NULL DEFAULT 'approved', -- 待确认 pending / 正常 approved
            ai_fixed   INTEGER NOT NULL DEFAULT 0,  -- 是否经 AI 复检规整 0/1
            orig_type  TEXT,                        -- 待确认前原题型快照
            orig_content TEXT,                      -- 待确认原题干快照
            orig_options TEXT,                      -- 待确认原题选项 JSON 快照
            orig_answer TEXT,                       -- 待确认原答案快照
            issue       TEXT,                        -- AI 标注的问题（如 non_question），可空
            updated_at TEXT,                         -- 题目内容最近变更时间，供 APP 缓存增量比对
            image_path  TEXT,                        -- 导入原图/截图相对路径（仅待确认核对用），可空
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
            user_id       INTEGER NOT NULL,          -- 做题人，进度按人独立隔离
            question_id   INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
            times         INTEGER DEFAULT 0,       -- 累计作答次数
            correct_times INTEGER DEFAULT 0,       -- 累计答对次数
            streak        INTEGER DEFAULT 0,       -- 当前连续答对次数（答错清零，达到设置次数后自动移出错题本）
            last_result   TEXT,                    -- 最近一次结果 correct / wrong / none
            is_wrong      INTEGER DEFAULT 0,       -- 是否在错题本 0/1
            is_favorite   INTEGER DEFAULT 0,        -- 是否收藏 0/1
            is_chop       INTEGER DEFAULT 0,        -- 是否斩题（自选重点攻克清单）0/1
            updated_at    TEXT,
            UNIQUE(user_id, question_id)
        )
        """
    )

    # 资料申请表：普通用户提交头像 / 昵称修改，管理员审批通过后才写入 users 表
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS profile_requests (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            type        TEXT NOT NULL,                  -- avatar 头像 / nickname 昵称
            payload     TEXT NOT NULL,                  -- avatar: 文件名；nickname: 新昵称
            status      TEXT NOT NULL DEFAULT 'pending', -- pending 待审 / approved 通过 / rejected 拒绝
            reviewer_id INTEGER REFERENCES users(id),
            created_at  TEXT DEFAULT (datetime('now','localtime')),
            reviewed_at TEXT
        )
        """
    )
    cur.execute("CREATE INDEX IF NOT EXISTS idx_profile_req_user ON profile_requests(user_id, status)")

    # 好友关系表：双向好友，约定 user_a < user_b，(user_a, user_b) 唯一
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS friendships (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_a     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            user_b     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            created_at TEXT DEFAULT (datetime('now','localtime')),
            UNIQUE(user_a, user_b)
        )
        """
    )

    # 好友申请表：from_user 发给 to_user，同意后写入 friendships；拒绝后可重新申请
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS friend_requests (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            from_user   INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            to_user     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            status      TEXT NOT NULL DEFAULT 'pending', -- pending 待处理 / approved 已同意 / rejected 已拒绝
            reviewer_id INTEGER REFERENCES users(id),
            created_at  TEXT DEFAULT (datetime('now','localtime')),
            reviewed_at TEXT
        )
        """
    )
    cur.execute("CREATE INDEX IF NOT EXISTS idx_friend_req_to ON friend_requests(to_user, status)")

    # 设置表：按账号存放个人练习偏好（乱序、自动跳转、错题阈值等），(owner_id, key) 唯一
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS settings (
            owner_id INTEGER,
            key      TEXT,
            value    TEXT,
            PRIMARY KEY (owner_id, key)
        )
        """
    )

    # 题库练习设置表：按题库独立保存自动跳题/乱序/音效/连续答对移出错题阈值，(deck_id, key) 唯一
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS deck_settings (
            deck_id INTEGER NOT NULL REFERENCES decks(id) ON DELETE CASCADE,
            key     TEXT NOT NULL,
            value   TEXT,
            PRIMARY KEY (deck_id, key)
        )
        """
    )

    # 好友个人练习设置覆盖表：好友访问他人公开题库时，练习设置只记在“本人+该题库”维度，
    # 不改动题库主人的 deck_settings，也不影响其他好友；(user_id, deck_id, key) 唯一
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS user_deck_settings (
            user_id  INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            deck_id  INTEGER NOT NULL REFERENCES decks(id) ON DELETE CASCADE,
            key      TEXT NOT NULL,
            value    TEXT,
            PRIMARY KEY (user_id, deck_id, key)
        )
        """
    )

    # 全局 AI（DeepSeek）配置表：API Key、复检/批改开关、接口地址、模型名、超时；(key) 唯一
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS ai_config (
            key   TEXT PRIMARY KEY,
            value TEXT
        )
        """
    )

    # ---- 旧库兼容迁移：老库 users 表没有 status 列时补齐，老账号默认已审核通过 ----
    user_cols = {row["name"] for row in cur.execute("PRAGMA table_info(users)").fetchall()}
    if "status" not in user_cols:
        cur.execute("ALTER TABLE users ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
    if "nickname" not in user_cols:
        cur.execute("ALTER TABLE users ADD COLUMN nickname TEXT NOT NULL DEFAULT ''")
    if "avatar" not in user_cols:
        cur.execute("ALTER TABLE users ADD COLUMN avatar TEXT NOT NULL DEFAULT ''")

    # ---- 旧库兼容：历史账号昵称已与登录名不一致时，以昵称为准对齐登录名 ----
    cur.execute("UPDATE users SET username=nickname WHERE nickname<>'' AND nickname<>username")

    # ---- 旧库兼容迁移：records 按用户隔离；老记录归属题目所属题库的 owner ----
    record_cols = {row["name"] for row in cur.execute("PRAGMA table_info(records)").fetchall()}
    if "user_id" not in record_cols:
        cur.execute("ALTER TABLE records ADD COLUMN user_id INTEGER")
        # 回填做题人：题目所属题库的 owner；关联不到的兜底挂到管理员(id=1)，避免 user_id 为空
        cur.execute(
            """
            UPDATE records SET user_id = (
                SELECT d.owner_id FROM questions q JOIN decks d ON d.id=q.deck_id
                WHERE q.id = records.question_id
            )
            """
        )
        cur.execute("UPDATE records SET user_id=1 WHERE user_id IS NULL")
        # 重建表以施加 (user_id, question_id) 联合唯一约束
        cur.execute("ALTER TABLE records RENAME TO records_old")
        cur.execute(
            """
            CREATE TABLE records (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id       INTEGER NOT NULL,
                question_id   INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
                times         INTEGER DEFAULT 0,
                correct_times INTEGER DEFAULT 0,
                streak        INTEGER DEFAULT 0,
                last_result   TEXT,
                is_wrong      INTEGER DEFAULT 0,
                is_favorite   INTEGER DEFAULT 0,
                is_chop       INTEGER DEFAULT 0,
                updated_at    TEXT,
                UNIQUE(user_id, question_id)
            )
            """
        )
        cur.execute(
            """
            INSERT INTO records (id, user_id, question_id, times, correct_times, streak,
                                 last_result, is_wrong, is_favorite, is_chop, updated_at)
            SELECT id, user_id, question_id, times, correct_times, streak,
                   last_result, is_wrong, is_favorite, 0, updated_at FROM records_old
            WHERE question_id IN (SELECT id FROM questions)
            """
        )
        cur.execute("DROP TABLE records_old")

    # ---- 旧库兼容：老库 records 表没有 is_chop 列时补齐（默认未斩题） ----
    record_cols_now = {row["name"] for row in cur.execute("PRAGMA table_info(records)").fetchall()}
    if "is_chop" not in record_cols_now:
        cur.execute("ALTER TABLE records ADD COLUMN is_chop INTEGER NOT NULL DEFAULT 0")

    # ---- 旧库兼容迁移：老库 decks 表没有 sort_order / owner_id 列时补齐 ----
    deck_cols = {row["name"] for row in cur.execute("PRAGMA table_info(decks)").fetchall()}
    if "sort_order" not in deck_cols:
        cur.execute("ALTER TABLE decks ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0")
    if "owner_id" not in deck_cols:
        cur.execute("ALTER TABLE decks ADD COLUMN owner_id INTEGER")
    if "is_public" not in deck_cols:
        cur.execute("ALTER TABLE decks ADD COLUMN is_public INTEGER NOT NULL DEFAULT 0")
    if "deleted_at" not in deck_cols:
        cur.execute("ALTER TABLE decks ADD COLUMN deleted_at TEXT")

    # ---- 旧库兼容迁移：questions 表补回收站软删除时间戳列、待确认状态与原题快照列 ----
    q_cols = {row["name"] for row in cur.execute("PRAGMA table_info(questions)").fetchall()}
    if "deleted_at" not in q_cols:
        cur.execute("ALTER TABLE questions ADD COLUMN deleted_at TEXT")
    if "status" not in q_cols:
        cur.execute("ALTER TABLE questions ADD COLUMN status TEXT NOT NULL DEFAULT 'approved'")
    if "ai_fixed" not in q_cols:
        cur.execute("ALTER TABLE questions ADD COLUMN ai_fixed INTEGER NOT NULL DEFAULT 0")
    for snap_col in ("orig_type", "orig_content", "orig_options", "orig_answer"):
        if snap_col not in q_cols:
            cur.execute(f"ALTER TABLE questions ADD COLUMN {snap_col} TEXT")
    if "issue" not in q_cols:
        cur.execute("ALTER TABLE questions ADD COLUMN issue TEXT")
    if "updated_at" not in q_cols:
        cur.execute("ALTER TABLE questions ADD COLUMN updated_at TEXT")
        # 历史题回填：以创建时间作为版本基准，缺失则取当前时间，避免首次比对被误判为全量过期
        cur.execute(
            "UPDATE questions SET updated_at = COALESCE(created_at, datetime('now','localtime')) WHERE updated_at IS NULL"
        )
    if "image_path" not in q_cols:
        cur.execute("ALTER TABLE questions ADD COLUMN image_path TEXT")

    # ---- 旧库兼容迁移：老库 settings 表没有 owner_id 列时，重建为按账号结构并迁移旧值 ----
    setting_cols = {row["name"] for row in cur.execute("PRAGMA table_info(settings)").fetchall()}
    if "owner_id" not in setting_cols:
        old_rows = cur.execute("SELECT key, value FROM settings").fetchall()
        cur.execute("DROP TABLE settings")
        cur.execute(
            """
            CREATE TABLE settings (
                owner_id INTEGER,
                key      TEXT,
                value    TEXT,
                PRIMARY KEY (owner_id, key)
            )
            """
        )
        for r in old_rows:
            cur.execute("INSERT INTO settings(owner_id, key, value) VALUES(NULL, ?, ?)", (r["key"], r["value"]))

    conn.commit()
    conn.close()
