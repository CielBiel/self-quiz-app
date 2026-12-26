# -*- coding: utf-8 -*-
"""
DeepSeek 大模型服务层（OpenAI 兼容接口）。

两类用途：
1. 题库复检：规则解析后规整题干 / 选项 / 题型；客观题答案与对错以源文件为准，AI 不改答案。
2. 简答 / 论述批改：给出百分制分数、得分要点、遗漏点与评语，结果当场展示、不入库。

配置来源优先级：数据库 ai_config 表 > 环境变量 > 默认值；页面保存后调用
refresh_config_from_db() 热生效，无需重启服务。密钥不写进仓库。

环境变量兜底：
  DEEPSEEK_API_KEY    密钥
  DEEPSEEK_BASE_URL   接口根地址，默认 https://api.deepseek.com
  DEEPSEEK_MODEL      模型名，默认 deepseek-chat
  DEEPSEEK_TIMEOUT    单次调用超时秒数，默认 20

设计原则：任何调用异常 / 超时 / 返回解析失败都不阻断主流程，返回 None 由上层降级。
"""
import json
import logging
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

logger = logging.getLogger("llm_service")

DEFAULTS = {
    "api_key": "",
    "base_url": "https://api.deepseek.com",
    "model": "deepseek-chat",
    "timeout": "20",
    "enabled_review": "1",   # 题库 AI 复检开关
    "enabled_essay": "1",    # 简答 AI 批改开关
}

# 内存配置；refresh_config_from_db() 从数据库覆盖
_cfg = dict(DEFAULTS)


def _load_dotenv() -> None:
    """读取工程根目录 .env 填充环境变量（不覆盖已存在的环境变量）。"""
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv()


def _init_from_env() -> None:
    """用环境变量初始化内存配置（数据库未配置时兜底）。"""
    _cfg["api_key"] = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    _cfg["base_url"] = os.environ.get("DEEPSEEK_BASE_URL", DEFAULTS["base_url"]).rstrip("/")
    _cfg["model"] = os.environ.get("DEEPSEEK_MODEL", DEFAULTS["model"])
    _cfg["timeout"] = os.environ.get("DEEPSEEK_TIMEOUT", DEFAULTS["timeout"])


_init_from_env()


def refresh_config_from_db() -> None:
    """从数据库 ai_config 读取全局配置覆盖内存；DB 空值/缺失保留现有值。"""
    try:
        from . import database  # 延迟导入，避免循环依赖
        conn = database.get_conn()
        rows = conn.execute("SELECT key, value FROM ai_config").fetchall()
        conn.close()
    except Exception as exc:
        logger.warning("读取 AI 配置失败：%s", exc)
        return
    for r in rows:
        k, v = r["key"], r["value"]
        if k not in _cfg:
            continue
        if v is None or v == "":
            continue
        _cfg[k] = v


def _on(value) -> bool:
    return str(value) in ("1", "true", "True", "on", "yes")


def api_key() -> str:
    return _cfg["api_key"].strip()


def _base_url() -> str:
    return _cfg["base_url"].rstrip("/")


def _model() -> str:
    return _cfg["model"]


def _timeout() -> float:
    try:
        return float(_cfg["timeout"])
    except (TypeError, ValueError):
        return 20.0


def enabled() -> bool:
    """是否已配置可用 API Key（兼容旧调用）。"""
    return bool(api_key())


def review_enabled() -> bool:
    """题库 AI 复检是否可用：已配 Key 且复检开关开启。"""
    return bool(api_key()) and _on(_cfg["enabled_review"])


def essay_enabled() -> bool:
    """简答 AI 批改是否可用：已配 Key 且批改开关开启。"""
    return bool(api_key()) and _on(_cfg["enabled_essay"])


def get_config() -> dict:
    """返回当前配置快照（含明文 Key，仅供后端内部使用，勿直接下发前端）。"""
    return dict(_cfg)


def _extract_json(text: str) -> dict:
    """从模型返回中提取首个 JSON 对象；剥离代码块包裹与多余说明。"""
    if not text:
        return {}
    text = text.strip()
    if "```" in text:
        text = re.sub(r"```(?:json)?", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return {}
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return {}


def _chat(messages: list, temperature: float = 0.2, timeout: float | None = None) -> str:
    """调用 chat/completions，返回模型文本；任何异常返回 None。

    timeout 为单次请求超时秒数；不传则使用配置中的超时值。
    """
    if not enabled():
        return None
    payload = {
        "model": _model(),
        "messages": messages,
        "temperature": temperature,
        "stream": False,
    }
    req = urllib.request.Request(
        f"{_base_url()}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key()}",
        },
        method="POST",
    )
    req_timeout = timeout if timeout is not None else _timeout()
    try:
        with urllib.request.urlopen(req, timeout=req_timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"]
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError,
            KeyError, IndexError, json.JSONDecodeError, ValueError) as exc:
        logger.warning("DeepSeek 调用失败：%s", exc)
        return None


# ---------------------------------------------------------------------------
# 题库复检
# ---------------------------------------------------------------------------

_REVIEW_SYSTEM = """你是一个题库校对助手。下面是从文档/截图中规则解析出的一道题，可能存在题干与选项串行、选项未拆出、题型识别错误、答案标记串入题干、计算题被误判成选择题等问题。

题型编码（type）取值与判定：
- single 单选：题干后有 A/B/C/D 等选项，仅一个正确选项；
- multi 多选：有选项，正确选项不少于两个；
- judge 判断：题干为陈述句，答案为“对/错”（√/✓/T/是 视为对，×/✘/F/否 视为错）；
- blank 填空：题干带下划线空位，答案为短语或词组；
- calc 计算：要求代入公式计算（如重大危险源判别、分级指标 R 计算），答案为计算过程与结果；
- essay 简答/问答/论述：要求文字阐述要点，答案为成段参考要点。

处理规则：
1. 客观题（单选、多选、判断）：答案字母、判断对错一律以源文件为准，绝对不要改动 answer 字段，不要替题目判断对错。
2. 判断题 answer 只保留“对/错”；源答案括号内的解释（如“×（硬度指…）”）剥离到 analysis 字段，不要留在 answer。
3. 只做结构规整：把串在题干里的选项拆回 options；补全题型；清理题干中混入的选项文字、答案括号标记、勾选符号；选项标号按 A、B、C、D 顺序整理。
4. 计算题（calc）/问答题（essay）：题目条件与设问归入 content，解答过程、公式、代入数字、最终结果归入 answer（参考答案），options 必须为空；不要把解答过程误拆成 A/B/C 选项。
5. 若整页只有答案/解答过程、没有待作答的设问（题干不含问号），issue 填 "answer_only"，content 留空或填解答要点。
6. 若题干明显是说明、前言、题记或非题目内容（没有可作答的问题），在 issue 字段标注 "non_question"。
7. 题干、选项文字保留原意，不要自行补写知识点或改写答案；手写潦草文字无法辨认时不要强行猜写，answer 可留空并对照原图。
8. 只输出 JSON，不要解释。"""

_REVIEW_USER_TMPL = """待校对题目（JSON）：
{raw}

OCR 整图原文（用于核对题型与拆分，可能含被切错到选项/题干里的解答行）：
{raw_text}

输出 JSON 字段：
- type: 题型编码，取值 single / multi / judge / blank / calc / essay
- content: 规整后的题干（计算题/问答的题目条件与设问；纯解答页可留空）
- options: 选项数组，每项 {{"label":"A","text":"..."}}；判断、填空、计算、问答为空数组
- answer: 客观题原样保留源文件答案；计算/问答/填空填解答过程或参考要点，不得编造
- analysis: 解析/参考要点/判断题括号解释，可为空字符串
- issue: 纯解答页填 "answer_only"，非题目填 "non_question"，否则空字符串
"""


def review_question(raw: dict, timeout: float | None = None) -> dict:
    """
    复检单道题，返回规整后的 dict；AI 不可用/开关关闭/解析失败返回 None。
    输入 raw: {type, content, options:[{label,text}], answer, analysis, raw_text, issue}
    输出: 同结构，外加 issue 字段；客观题答案保持源文件不变，主观题答案填提取的解答过程。
    timeout: 单题调用超时秒数，不传用配置值。
    """
    if not review_enabled():
        return None
    raw_dump = json.dumps(raw, ensure_ascii=False, indent=2)
    raw_text = raw.get("raw_text", "") or ""
    messages = [
        {"role": "system", "content": _REVIEW_SYSTEM},
        {"role": "user", "content": _REVIEW_USER_TMPL.format(raw=raw_dump, raw_text=raw_text)},
    ]
    content = _chat(messages, temperature=0.1, timeout=timeout)
    if content is None:
        return None
    parsed = _extract_json(content)
    if not parsed:
        return None

    options = []
    for opt in parsed.get("options", []) or []:
        if isinstance(opt, dict) and opt.get("text"):
            options.append({
                "label": str(opt.get("label", "")).strip() or "A",
                "text": str(opt["text"]).strip(),
            })

    issue = str(parsed.get("issue", "") or "").strip()
    # 纯解答页允许题干为空；其余题目题干为空视为解析失败，降级保留规则结果
    if not parsed.get("content") and issue != "answer_only":
        return None

    return {
        "type": str(parsed.get("type", raw.get("type", "essay"))).strip(),
        "content": str(parsed.get("content", "")).strip(),
        "options": options,
        "answer": str(parsed.get("answer", raw.get("answer", ""))).strip(),
        "analysis": str(parsed.get("analysis", raw.get("analysis", "")) or "").strip(),
        "issue": issue,
    }


# ---------------------------------------------------------------------------
# 简答 / 论述批改
# ---------------------------------------------------------------------------

_GRADE_SYSTEM = """你是一名严谨的阅卷老师。根据题目题干、参考答案和学生作答进行批改。

评分要求：
1. 百分制 0-100 分，按要点给分，言之成理可酌情给分。
2. 指出参考答案中被答到的得分要点，以及学生遗漏的要点。
3. 评语简明扼要，指出优点与不足。
4. 只输出 JSON，不要解释。"""

_GRADE_USER_TMPL = """题目：{content}

参考答案：{reference}

学生作答：{answer}

输出 JSON 字段：
- score: 0-100 的整数
- key_points: 学生答到的要点数组（字符串）
- missing: 学生遗漏的要点数组（字符串）
- comment: 总评语（字符串）
"""


def grade_essay(content: str, reference: str, user_answer: str, timeout: float | None = None) -> dict:
    """
    批改简答/论述，返回 {score, key_points, missing, comment}；不可用/开关关闭返回 None。
    结果仅当场展示，不持久化。timeout: 单次调用超时秒数，不传用配置值。
    """
    if not essay_enabled():
        return None
    if not content:
        return None
    messages = [
        {"role": "system", "content": _GRADE_SYSTEM},
        {"role": "user", "content": _GRADE_USER_TMPL.format(
            content=content or "",
            reference=reference or "（无参考答案）",
            answer=user_answer or "（未作答）",
        )},
    ]
    text = _chat(messages, temperature=0.3, timeout=timeout)
    if text is None:
        return None
    parsed = _extract_json(text)
    if not parsed:
        return None

    try:
        score = int(round(float(parsed.get("score", 0))))
    except (TypeError, ValueError):
        score = 0
    score = max(0, min(100, score))

    def _str_list(v):
        if not v:
            return []
        if isinstance(v, str):
            return [v]
        return [v]

    return {
        "score": score,
        "key_points": _str_list(parsed.get("key_points")),
        "missing": _str_list(parsed.get("missing")),
        "comment": str(parsed.get("comment", "") or "").strip(),
    }


# ---------------------------------------------------------------------------
# AI 题库助手（对话式建议；仅返回建议，落地由后端校验后执行）
# ---------------------------------------------------------------------------

# 题型编码与 main.py QUESTION_TYPES 对齐，这里硬编码避免循环导入
_ASSISTANT_TYPES = ("single", "multi", "judge", "blank", "calc", "essay")

_ASSISTANT_SYSTEM = """你是一个题库整理助手，帮助用户在对话中检查、修改、补充当前题库的题目。

题型编码（type）：
- single 单选；multi 多选；judge 判断（答案“对/错”）；blank 填空；calc 计算；essay 问答/简答/论述。

你可以给出以下四类建议（action）：
1. edit 修改：定位到现有题目（question_id 必须是上下文里给出的真实 id），给出整理后的题干/选项/答案/解析；
2. delete 删除：建议删除某道现有题（question_id 真实存在），并说明原因；
3. add 补题：按用户要求补一道新题（不要填 question_id）；
4. suggest 提示：仅文字指出问题或参考要点，不改动题目。

规则：
- 题干、选项保留原意；选项标号按 A、B、C、D 顺序整理；判断题答案只保留“对/错”。
- 若上下文里找不到可对应的题，不要编造 question_id；属于新增就用 add。
- 只输出 JSON，不要额外解释文字。"""

_ASSISTANT_USER_TMPL = """题库：{deck_title}

当前题库题目（id｜题型｜题干｜选项｜答案｜解析）：
{questions}

用户要求：{message}

输出 JSON 字段：
- reply: 给用户的简短自然语言回复（字符串）
- actions: 建议数组，每项：
  - kind: edit / delete / add / suggest
  - question_id: 现有题 id（add 时省略或为 null）
  - reason: 这条建议的原因（字符串）
  - question: 仅 edit/add 时给出，含 type, content, options(数组 {{"label","text"}}), answer, analysis；delete/suggest 可省略
"""


def _norm_assistant_question(q: dict) -> dict:
    """规整助手返回的题目结构，字段兜底，题型与选项清洗。"""
    qtype = str(q.get("type", "essay")).strip()
    if qtype not in _ASSISTANT_TYPES:
        qtype = "essay"
    options = []
    for opt in q.get("options", []) or []:
        if isinstance(opt, dict) and opt.get("text"):
            options.append({
                "label": str(opt.get("label", "")).strip() or "A",
                "text": str(opt["text"]).strip(),
            })
    return {
        "type": qtype,
        "content": str(q.get("content", "") or "").strip(),
        "answer": str(q.get("answer", "") or "").strip(),
        "analysis": str(q.get("analysis", "") or "").strip(),
        "options": options,
    }


def assistant_chat(deck_title: str, questions_text: str, message: str,
                   timeout: float | None = None) -> dict | None:
    """
    对话式题库助手：返回 {reply, actions}；AI 不可用 / 调用或解析失败返回 None。
    actions 为建议列表，落地需后端二次校验归属后执行。
    """
    if not enabled():
        return None
    user = _ASSISTANT_USER_TMPL.format(
        deck_title=deck_title or "（未命名）",
        questions=questions_text or "（暂无题目）",
        message=message or "",
    )
    messages = [
        {"role": "system", "content": _ASSISTANT_SYSTEM},
        {"role": "user", "content": user},
    ]
    text = _chat(messages, temperature=0.2, timeout=timeout)
    if text is None:
        return None
    parsed = _extract_json(text)
    if not parsed:
        return None

    raw_actions = parsed.get("actions")
    if not isinstance(raw_actions, list):
        raw_actions = []
    actions: list[dict] = []
    for a in raw_actions:
        if not isinstance(a, dict):
            continue
        kind = str(a.get("kind", "")).strip()
        if kind not in ("edit", "delete", "add", "suggest"):
            continue
        item: dict = {"kind": kind, "reason": str(a.get("reason", "") or "").strip()}
        # edit/delete 必须绑定真实存在的题；add 不带 question_id
        if kind != "add":
            try:
                item["question_id"] = int(a.get("question_id"))
            except (TypeError, ValueError):
                continue
        q = a.get("question")
        if isinstance(q, dict):
            item["question"] = _norm_assistant_question(q)
        actions.append(item)

    return {"reply": str(parsed.get("reply", "") or "").strip(), "actions": actions}
