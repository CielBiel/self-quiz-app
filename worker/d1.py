# -*- coding: utf-8 -*-
"""
Cloudflare D1 数据访问封装（Python Workers 版）。
- 现有本地版使用 sqlite3 同步连接；Worker 环境没有本地磁盘，数据库走 D1 绑定。
- 这里把 D1 原生异步 API 包成三个常用方法：all / first / run，行数据统一转成字典。
"""
from typing import Any, Optional


class D1DB:
    """对单个 D1 绑定的轻量异步封装。"""

    def __init__(self, binding: Any):
        self._db = binding

    async def all(self, sql: str, *args: Any) -> list[dict]:
        """查询多行，返回字典列表；无结果时返回空列表。"""
        stmt = self._db.prepare(sql)
        if args:
            stmt = stmt.bind(*args)
        res = await stmt.run()
        rows = getattr(res, "results", None)
        if rows is None:
            # 兼容返回纯列表的情况
            rows = res if isinstance(res, list) else []
        return [dict(r) for r in rows]

    async def first(self, sql: str, *args: Any) -> Optional[dict]:
        """查询单行，返回字典；无结果时返回 None。"""
        stmt = self._db.prepare(sql)
        if args:
            stmt = stmt.bind(*args)
        row = await stmt.first()
        return dict(row) if row else None

    async def run(self, sql: str, *args: Any) -> dict:
        """执行写入（INSERT/UPDATE/DELETE），返回 meta（含 changes、last_row_id）。"""
        stmt = self._db.prepare(sql)
        if args:
            stmt = stmt.bind(*args)
        res = await stmt.run()
        meta = getattr(res, "meta", {}) or {}
        return {
            "changes": meta.get("changes", 0),
            "last_row_id": meta.get("last_row_id", 0),
        }
