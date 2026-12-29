# -*- coding: utf-8 -*-
"""
一次性维护脚本：回刷判断题答案中的不规范写法。

口径（与入库解析器保持一致，复用 app.parser._split_judge）：
- 「×（解释…）」「√」「对/错/正确/错误」等可识别写法 → 答案归一为「对/错」；
  括号内解释并入解析（analysis），不丢弃说明文字。
- 无法识别对错的脏答案（如「C」、整段题干/短语、「原题未标注答案」）保留原样，列入未识别清单。
- 单选/多选/填空/计算/问答/unknown 一律不动；空答案只统计、不补写。

用法（在工程根目录、虚拟环境下）：
    # 先dry-run，只统计和列清单，不写库
    python deploy/normalize_judge_answers.py
    # 核对无误后真正写库
    python deploy/normalize_judge_answers.py --apply
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import database
from app.parser import _split_judge

VALID_JUDGE = ("对", "错")


def main() -> int:
    ap = argparse.ArgumentParser(description="判断题答案归一维护脚本")
    ap.add_argument("--apply", action="store_true", help="真正写库；缺省为 dry-run 只统计")
    args = ap.parse_args()

    conn = database.get_conn()
    rows = conn.execute(
        "SELECT id, status, answer, analysis FROM questions WHERE deleted_at IS NULL AND type='judge' ORDER BY id"
    ).fetchall()

    changed = []          # 将被归一的题
    already = 0           # 已是规范答案
    empty = 0             # 空答案
    unrecognized = []     # 无法识别对错，保留原样

    for r in rows:
        raw = (r["answer"] or "").strip()
        if not raw:
            empty += 1
            continue
        ans, note = _split_judge(raw)
        if ans not in VALID_JUDGE:
            unrecognized.append((r["id"], r["status"], raw[:50]))
            continue
        if raw == ans:
            already += 1
            continue
        # 括号解释并入解析：原有解析在前，解释在后，去空行
        old_analysis = (r["analysis"] or "").strip()
        parts = [p for p in (old_analysis, (note or "").strip()) if p]
        new_analysis = "\n".join(parts)
        changed.append({
            "id": r["id"], "status": r["status"], "from": raw,
            "to": ans, "note": note or "", "analysis": new_analysis,
        })

    # 其他题型概览（不改）
    other = conn.execute(
        "SELECT type, COUNT(*) n FROM questions WHERE deleted_at IS NULL GROUP BY type"
    ).fetchall()
    other_dist = {r["type"]: r["n"] for r in other}

    print(f"判断题总数：{len(rows)}")
    print(f"  已规范（对/错）：{already}")
    print(f"  待归一：{len(changed)}（对 {sum(1 for c in changed if c['to']=='对')} / 错 {sum(1 for c in changed if c['to']=='错')}）")
    print(f"  空答案：{empty}")
    print(f"  未识别（保留原样）：{len(unrecognized)}")
    print(f"  其他题型（未动）：{other_dist}")

    if changed:
        print("\n待归一明细：")
        for c in changed:
            print(f"  #{c['id']} [{c['status']}] {c['from'][:30]} -> {c['to']}"
                  + (f"（解释并入解析：{c['note'][:24]}…）" if c["note"] else ""))

    if unrecognized:
        print("\n未识别清单（保留原样，需人工核对）：")
        for qid, status, raw in unrecognized:
            print(f"  #{qid} [{status}] {raw}")

    if not args.apply:
        print("\n[dry-run] 未写库。确认无误后加 --apply 执行回刷。")
        conn.close()
        return 0

    if not changed:
        print("\n无需回刷，未写库。")
        conn.close()
        return 0

    for c in changed:
        conn.execute(
            "UPDATE questions SET answer=?, analysis=?, updated_at=datetime('now','localtime') WHERE id=?",
            (c["to"], c["analysis"], c["id"]),
        )
    conn.commit()
    print(f"\n[apply] 已回刷 {len(changed)} 条判断题答案。")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
