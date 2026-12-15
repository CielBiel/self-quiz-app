# -*- coding: utf-8 -*-
"""一次性脚本：把样例 Word 题库导入本地 SQLite 数据库。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import database, importer

# 首次运行先建表
database.init_db()

DOCX = r"D:\Doubao\Storage\Python\毛概题库.docx"
result = importer.import_docx(DOCX, deck_name="毛概题库")
print("导入结果：")
for k, v in result.items():
    print(f"  {k}: {v}")
