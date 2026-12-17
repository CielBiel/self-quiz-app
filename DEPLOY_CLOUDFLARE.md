# 部署到 Cloudflare（Workers + D1）指南

本仓库同时保留两套可运行形态：

- **本地版**：`app/` + SQLite 文件，`uvicorn` 启动，供局域网调试（见 README.md）。
- **云端版**：`worker/` + Cloudflare D1，跑在 Python Workers 上，静态前端由 Workers Static Assets 托管，可通过 `*.workers.dev` 公网访问。

两套形态共用同一份前端 `app/static/index.html`，后端接口路径一致。

## 一、方案与限制（先读）

- Python Workers 基于 Pyodide（CPython 编译到 WebAssembly），**没有本地磁盘**，云端数据库必须用 D1（SQLite 语义的托管库），不能读写 `data/quiz.db` 文件。
- 云端后端**不使用 FastAPI / Pydantic 等第三方包**，仅依赖 Workers 内置运行时能力与 Python 标准库，避免运行时因缺少第三方模块而报 `ModuleNotFoundError`。
- 免费版额度：10 万请求/天、单次调用 10ms CPU、内存 128MB；D1 有独立免费额度。自用刷题规模足够。
- 做题记录（错题、收藏、正确率）**不随仓库迁移**，云端从零开始；种子数据只含题库。
- 鉴权密钥与默认密码在首次请求时自动写入 D1；初始密码仍为 `admin123`，登录后请修改。

### 关于 Python 运行时 SDK（重要）

自 2026-04-21 起，Python Workers 默认要求由 `pywrangler` 在部署时把 `workers-runtime-sdk` 打包进 Worker；若直接用 `wrangler deploy` / API 上传、且没有 vendored SDK 文件，运行时会报：

```
ModuleNotFoundError: No module named 'workers'
You need to update to workers-py >= 1.9 or to pass disable_python_external_sdk
[code: 10021]
```

本项目是纯标准库 + 内置 FFI 写法，不走 pywrangler 打包，因此在 `wrangler.jsonc` 的 `compatibility_flags` 中加入了 `"disable_python_external_sdk"`，让运行时回到内置 SDK 模式。**不要删掉这个标志**，否则直传部署会再次出现上面的报错。

## 二、目录说明

```
worker/
├── entry.py        # Worker 入口：原生路由分发 + 业务处理器（零第三方依赖）
├── d1.py           # D1 异步封装（all / first / run）
├── cloud_auth.py   # 云端鉴权（HMAC-SHA256 + salt，secret 存 D1）
├── cloud_docx.py   # 标准库解析 .docx 段落（保留备用，云端入口未挂载）
├── cloud_parser.py # 纯字符串题库解析（保留备用，云端入口未挂载）
├── schema.sql      # D1 建表脚本（首次执行一次）
└── seed.sql        # 题库种子数据（269 题）
scripts/
└── export_d1_sql.py# 本地 SQLite -> seed.sql 导出脚本
wrangler.jsonc      # Worker 配置（入口、静态资产、D1 绑定、兼容标志）
pyproject.toml      # Python 依赖（运行时为空）；dev 为 SDK 开发依赖
```

## 三、前置条件

1. 一个 Cloudflare 账号（免费版即可）。
2. 代码已推送到 GitHub 仓库。

## 四、首次部署步骤

### 1. 创建 D1 数据库

在仓库根目录执行（用 npx 免全局安装 wrangler）：

```bash
npx wrangler d1 create quiz-db
```

命令会输出绑定配置，其中包含 `database_id`，把它填进 `wrangler.jsonc`：

```jsonc
"d1_databases": [
  {
    "binding": "DB",
    "database_name": "quiz-db",
    "database_id": "这里填命令返回的 database_id"
  }
]
```

### 2. 建表并灌入题库

```bash
npx wrangler d1 execute quiz-db --file=worker/schema.sql
npx wrangler d1 execute quiz-db --file=worker/seed.sql
```

> 若以后本地题库有增改，重新运行 `python scripts/export_d1_sql.py` 刷新 `worker/seed.sql`，再执行上面的导入命令。

### 3. 发布 Worker

**方式 A：连接 GitHub 自动构建（推荐）**

1. Cloudflare 控制台 → Workers & Pages → Create → 连接 Git 仓库，选择本仓库与 `main` 分支。
2. 框架识别为 Python Worker；入口以仓库内 `wrangler.jsonc` 为准（`main: worker/entry.py`）。`compatibility_flags` 已含 `python_workers` 与 `disable_python_external_sdk`。
3. 保存后 Cloudflare 自动构建部署；之后 push 到 `main` 会自动重新构建。

> 构建命令默认 `npx wrangler deploy`。本项目运行时无第三方依赖，配合 `disable_python_external_sdk` 标志即可打包；只有当你在运行时引入了需要打包的第三方 Python 包时，才需要在控制台 Settings → Builds 把 Deploy command 改为 `uv run pywrangler deploy`。

**方式 B：本机 CLI 直接部署（备选）**

```bash
uv run pywrangler deploy
```

部署成功后控制台给出 `https://<worker名>.<子域>.workers.dev` 地址。

### 4. 验证

- 浏览器打开该 workers.dev 地址，应出现登录页，初始密码 `admin123`。
- 登录后能看到 269 题题库；顺序 / 随机 / 错题 / 收藏 / 答题卡 / 模拟考试流程与本地版一致。

## 五、与本地版的差异

| 项 | 本地版（app/） | 云端版（worker/） |
| --- | --- | --- |
| 数据库 | SQLite 文件 `data/quiz.db` | Cloudflare D1 绑定 `DB` |
| 后端框架 | FastAPI + Uvicorn | Workers 原生 fetch 入口（零第三方依赖） |
| Word 解析 | python-docx | 标准库 zipfile + XML（云端入口未挂载） |
| 密码哈希 | PBKDF2-HMAC-SHA256 | 单次 HMAC-SHA256 + salt（适配免费版 CPU 限制） |
| 做题记录 | 随本地文件 | 存 D1，多端共享 |

## 六、注意与排错

- **改了前端**：`app/static/index.html` 同时被 Worker 静态资产引用，push 后重新构建即生效；手机端若仍旧页面，强刷或清缓存。
- **D1 报找不到表**：说明 `schema.sql` 未执行成功，回到第 2 步重跑。
- **接口 401**：先调 `/api/login` 拿 token；前端会自动带 `Authorization` 头。
- **Worker 启动报 `No module named 'workers'`（code 10021）**：检查 `wrangler.jsonc` 的 `compatibility_flags` 是否保留了 `disable_python_external_sdk`；本项目未用 pywrangler 打包外部 SDK，缺这个标志就会触发该报错。
- **Worker 启动报 `No module named 'fastapi'`**：说明部署包仍在加载旧的 FastAPI 版入口；确认远程 `worker/entry.py` 已是原生零依赖版、构建检出的是最新 `main` 提交。
- **云端暂不提供 Word 导入**：题库增减请在本地导入后用 `seed.sql` 同步到 D1；`cloud_parser.py` / `cloud_docx.py` 保留在仓库备用。
- `requirements.txt` 仅服务本地版（`pip install -r requirements.txt`）；云端 Worker 运行时不读取它，其依赖以 `pyproject.toml` 为准（当前为空）。
- 本地版不受云端改造影响，`python -m uvicorn app.main:app` 仍可正常局域网使用。
