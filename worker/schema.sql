-- Cloudflare D1 建表脚本（云端版，结构与本地 SQLite 保持一致）
-- 首次部署后执行一次：wrangler d1 execute quiz-db --file=worker/schema.sql

CREATE TABLE IF NOT EXISTS decks (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    source     TEXT,
    created_at TEXT DEFAULT (datetime('now','localtime')),
    updated_at TEXT DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS questions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    deck_id    INTEGER NOT NULL,
    type       TEXT NOT NULL,
    content    TEXT NOT NULL,
    answer     TEXT,
    analysis   TEXT,
    note       TEXT DEFAULT '',
    order_no   INTEGER DEFAULT 0,
    created_at TEXT DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS options (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    question_id INTEGER NOT NULL,
    label       TEXT NOT NULL,
    text        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS records (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    question_id   INTEGER NOT NULL UNIQUE,
    times         INTEGER DEFAULT 0,
    correct_times INTEGER DEFAULT 0,
    streak        INTEGER DEFAULT 0,
    last_result   TEXT,
    is_wrong      INTEGER DEFAULT 0,
    is_favorite   INTEGER DEFAULT 0,
    updated_at    TEXT
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

INSERT OR IGNORE INTO settings(key, value) VALUES('wrong_remove_streak', '3');
