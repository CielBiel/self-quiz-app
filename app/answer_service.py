# -*- coding: utf-8 -*-
"""
答题判分与做题记录服务。
- 客观题（单选/多选/判断）自动判分；主观题（简答论述）不自动判分。
- 每答一题，累计作答次数、答对次数，并更新错题/收藏状态。
"""
from . import database


def grade(qtype: str, user_answer: str, correct_answer: str):
    """
    判分。
    :return: True 答对 / False 答错 / None 主观题不判分
    """
    # 主观题（简答/论述、填空、计算）需自行对照参考答案，不自动判分
    if qtype in ("essay", "blank", "calc"):
        return None

    user = (user_answer or "").strip()
    correct = (correct_answer or "").strip()

    if qtype == "multi":
        # 多选按选项集合比较，兼容字母串或逗号分隔
        user_set = set(ch for ch in user if ch.isalpha())
        correct_set = set(ch for ch in correct if ch.isalpha())
        return user_set == correct_set

    # 判断题：兼容历史提交成 A/B 的作答，映射 A→对、B→错后归一比较
    if qtype == "judge":
        user = user.replace(" ", "")
        correct = correct.replace(" ", "")
        if user in ("A", "对", "正确", "√", "T", "t", "是"):
            user = "对"
        elif user in ("B", "错", "错误", "×", "F", "f", "否"):
            user = "错"
        return user == correct

    # 单选：字符串归一后比较
    return user == correct


def _deck_wrong_threshold(conn, deck_id: int) -> int:
    """
    读取当前题库“连续答对几次后自动移出错题本”的阈值。
    存 deck_settings 键 wrong_remove_streak；0 表示答对也不移除。非法值回退默认 3，钳制在 0~10。
    """
    row = conn.execute(
        "SELECT value FROM deck_settings WHERE deck_id=? AND key='wrong_remove_streak'",
        (deck_id,),
    ).fetchone()
    raw = row["value"] if row else "3"
    try:
        n = int(str(raw).strip())
    except (TypeError, ValueError):
        return 3
    return max(0, min(10, n))


def record_answer(question_id: int, user_answer: str, user_id: int) -> dict:
    """
    提交一次作答，写入/更新当前用户在该题的记录。
    错题规则：答错自动进错题本；在任意练习中连续答对达到阈值后自动移出，中途答错一次连续计数清零。
    :return: 判分结果与最新统计
    """
    conn = database.get_conn()
    q = conn.execute("SELECT type, answer, deck_id FROM questions WHERE id=?", (question_id,)).fetchone()
    if not q:
        conn.close()
        raise ValueError("题目不存在")

    correct = grade(q["type"], user_answer, q["answer"])

    # 读取或新建当前用户在该题的记录
    row = conn.execute(
        "SELECT * FROM records WHERE question_id=? AND user_id=?",
        (question_id, user_id),
    ).fetchone()
    times = (row["times"] if row else 0) + 1
    correct_times = (row["correct_times"] if row else 0)
    streak_old = row["streak"] if row else 0
    is_wrong_old = row["is_wrong"] if row else 0

    threshold = _deck_wrong_threshold(conn, q["deck_id"])
    removed = False  # 本次作答是否把该题移出错题本

    if correct is True:
        # 答对：连续答对次数 +1，累计答对次数 +1
        streak = streak_old + 1
        correct_times += 1
        if is_wrong_old == 1 and threshold > 0 and streak >= threshold:
            # 达到阈值：自动移出错题本
            is_wrong = 0
            removed = True
        else:
            is_wrong = is_wrong_old
        last_result = "correct"
    elif correct is False:
        # 答错：连续计数清零，重新进/留在错题本
        streak = 0
        is_wrong = 1
        last_result = "wrong"
    else:
        # 主观题不判分：连续计数、错题标记均保持不变
        streak = streak_old
        is_wrong = is_wrong_old
        last_result = "none"

    is_favorite = row["is_favorite"] if row else 0
    is_chop = row["is_chop"] if row else 0

    conn.execute(
        """
        INSERT INTO records (user_id, question_id, times, correct_times, streak, last_result, is_wrong, is_favorite, is_chop, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now','localtime'))
        ON CONFLICT(user_id, question_id) DO UPDATE SET
            times=excluded.times,
            correct_times=excluded.correct_times,
            streak=excluded.streak,
            last_result=excluded.last_result,
            is_wrong=excluded.is_wrong,
            is_favorite=excluded.is_favorite,
            is_chop=excluded.is_chop,
            updated_at=excluded.updated_at
        """,
        (user_id, question_id, times, correct_times, streak, last_result, is_wrong, is_favorite, is_chop),
    )
    conn.commit()
    conn.close()

    accuracy = round(correct_times / times * 100, 1) if times else 0
    return {
        "correct": correct,
        "times": times,
        "correct_times": correct_times,
        "accuracy": accuracy,
        "streak": streak,
        "is_wrong": is_wrong,
        "removed": removed,
    }


def reset_deck_records(deck_id: int, user_id: int) -> dict:
    """
    重置当前用户在某题库的作答记录：清空作答次数、答对次数、最近结果与错题标记，
    但保留收藏状态（is_favorite 不动）。用于“重新练习”时答题卡回到全白基底。
    :return: 被重置的记录条数
    """
    conn = database.get_conn()
    cur = conn.execute(
        """
        UPDATE records
        SET times = 0,
            correct_times = 0,
            streak = 0,
            last_result = NULL,
            is_wrong = 0
        WHERE user_id = ?
          AND question_id IN (SELECT id FROM questions WHERE deck_id = ?)
        """,
        (user_id, deck_id),
    )
    conn.commit()
    count = cur.rowcount
    conn.close()
    return {"reset": count}


def toggle_favorite(question_id: int, user_id: int) -> dict:
    """切换当前用户对该题的收藏状态，返回最新是否收藏。"""
    conn = database.get_conn()
    row = conn.execute(
        "SELECT is_favorite FROM records WHERE question_id=? AND user_id=?",
        (question_id, user_id),
    ).fetchone()
    fav = 0 if (row and row["is_favorite"]) else 1
    conn.execute(
        """
        INSERT INTO records (user_id, question_id, is_favorite, updated_at)
        VALUES (?, ?, ?, datetime('now','localtime'))
        ON CONFLICT(user_id, question_id) DO UPDATE SET is_favorite=excluded.is_favorite
        """,
        (user_id, question_id, fav),
    )
    conn.commit()
    conn.close()
    return {"is_favorite": fav}


def remove_wrong(question_id: int, user_id: int) -> dict:
    """
    把当前用户的某道题移出错题本：仅清除错题标记 is_wrong，
    保留作答次数、答对次数、连续答对计数，以及收藏、斩题状态不动。
    :return: 是否命中记录、最新错题标记
    """
    conn = database.get_conn()
    cur = conn.execute(
        """
        UPDATE records
        SET is_wrong = 0, updated_at = datetime('now','localtime')
        WHERE question_id = ? AND user_id = ?
        """,
        (question_id, user_id),
    )
    conn.commit()
    removed = cur.rowcount > 0
    conn.close()
    return {"is_wrong": 0, "removed": removed}


def toggle_chop(question_id: int, user_id: int) -> dict:
    """切换当前用户对该题的斩题状态，返回最新是否斩题。"""
    conn = database.get_conn()
    row = conn.execute(
        "SELECT is_chop FROM records WHERE question_id=? AND user_id=?",
        (question_id, user_id),
    ).fetchone()
    chop = 0 if (row and row["is_chop"]) else 1
    conn.execute(
        """
        INSERT INTO records (user_id, question_id, is_chop, updated_at)
        VALUES (?, ?, ?, datetime('now','localtime'))
        ON CONFLICT(user_id, question_id) DO UPDATE SET is_chop=excluded.is_chop
        """,
        (user_id, question_id, chop),
    )
    conn.commit()
    conn.close()
    return {"is_chop": chop}
