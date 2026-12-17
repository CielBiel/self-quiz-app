# 部署到 Cloudflare（Workers + D1）指南

本仓库同时保留两套可运行形态：

- **本地版**：`app/` + SQLite 文件，`uvicorn` 启动，供局域网调试（见 README.md）。
- **云端版**：`worker/` + Cloudflare D1，跑在 Python Workers 上，静态前端由 Workers Static Assets 托管，可通过 `*.workers.dev` 公网访问。

两套形态共用同一份前端 `app/static/index.html`，后端接口路径一致。

## 一、方案与限制（先读）

- Python Workers 基于 Pyodide（CPython 编译到 WebAssembly），**没有本地磁盘**，因此云端数据库必须用 D1（SQLite 语义的托管库），不能读写 `data/quiz.db` 文件。
- 第三方包仅支持纯 Python 包、Pyodide 内置包或带 PyEmscripten wheel 的包；带 C 扩展的 `python-docx` / `lxml` 不打包。云端 Word 导入改用标准库 `zipfile + xml.etree` 解析。
- 免费版额度：10 万请求/天、单次调用 10ms CPU、内存 128MB；D1 有独立免费额度。自用刷题规模足够。
- 做题记录（错题、收藏、正确率）**不随仓库迁移**，云端从零开始；种子数据只含题库。
- 鉴权密钥与默认密码在首次请求时自动写入 D1；初始密码仍为 `admin123`，登录后请修改。

## 二、目录说明

```
worker/
├── entry.py        # Worker 入口：FastAPI 路由 + ASGI 挂载
├── d1.py           # D1 异步封装（all / first / run）
├── cloud_auth.py   # 云端鉴权（HMAC-SHA256 + salt，secret 存 D1）
├── cloud_docx.py   # 标准库解析 .docx 段落
├── cloud_parser.py # 纯字符串题库解析（与本地 parser 一致）
├── schema.sql      # D1 建表脚本（首次执行一次）
└── seed.sql        # 题库种子数据（脚本自动生成，269 题）
scripts/
└── export_d1_sql.py# 本地 SQLite -> seed.sql 导出脚本
wrangler.jsonc      # Worker 配置（入口、静态资产、D1 绑定）
pyproject.toml      # Python 依赖与 pywrangler 开发依赖
```

## 三、前置条件

1. 一个 Cloudflare 账号（免费版即可）。
2. 本机安装 Node.js（已装 v22）；本地调试/CLI 部署另需 [uv](https://docs.astral.sh/uv/)。
3. 代码已推送到 GitHub 仓库。

## 四、首次部署步骤

### 1. 创建 D1 数据库

在仓库根目录执行（用 npx 免全局安装 wrangler）：

```bash
npx wrangler d1 create quiz-db
```

命令会输出一段绑定配置，其中包含 `database_id`。把它填进 `wrangler.jsonc`：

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
# 建表
npx wrangler d1 execute quiz-db --file=worker/schema.sql
# 灌入本地题库种子数据
npx wrangler d1 execute quiz-db --file=worker/seed.sql
```

> 若以后本地题库有增改，重新运行 `python scripts/export_d1_sql.py` 刷新 `worker/seed.sql`，再执行上面的导入命令（重复导入前按需清理旧表）。

### 3. 发布 Worker

**方式 A：连接 GitHub 自动构建（推荐，按需）**

1. Cloudflare 控制台 → Workers & Pages → Create → 连接 Git 仓库，选择本仓库与 `main` 分支。
2. 框架/构建识别为 Python Worker；入口以仓库内 `wrangler.jsonc` 为准（`main: worker/entry.py`，已带 `python_workers` 兼容标志）。
3. 保存后 Cloudflare 自动构建部署；之后 push 到 `main` 会自动重新构建。

**方式 B：本机 CLI 直接部署（备选）**

```bash
uv sync
uv run pywrangler deploy
```

部署成功后控制台给出 `https://<worker名>.<子域>.workers.dev` 地址。

### 4. 验证

- 浏览器打开该 workers.dev 地址，应出现登录页，初始密码 `admin123`。
- 登录后能看到 269 题题库；顺序 / 随机 / 错题 / 收藏 / 答题卡流程与本地版一致。

## 五、与本地版的差异

| 项 | 本地版（app/） | 云端版（worker/） |
| --- | --- | --- |
| 数据库 | SQLite 文件 `data/quiz.db` | Cloudflare D1 绑定 `DB` |
| 启动 | `uvicorn app.main:app` | Python Workers ASGI 入口 |
| Word 解析 | python-docx | 标准库 zipfile + XML |
| 密码哈希 | PBKDF2-HMAC-SHA256 | 单次 HMAC-SHA256 + salt（适配免费版 CPU 限制） |
| 做题记录 | 随本地文件 | 存 D1，多端共享 |

## 六、注意与排错

- **改了前端**：`app/static/index.html` 同时被 Worker 静态资产引用，push 后重新构建即生效；手机端若仍旧页面，强刷或清缓存。
- **D1 报找不到表**：说明 `schema.sql` 未执行成功，回到第 2 步重跑。
- **接口 401**：先调 `/api/login` 拿 token；前端会自动带 `Authorization` 头。
- **Worker 启动报错**：在控制台查看部署日志；常见为 D1 `database_id` 未填、绑定名与代码不一致（代码里绑定名 `DB`、`ASSETS`）。
- **上传 Word 导入**：云端保留了 `/api/import` 接口，解析走标准库；multipart 上传在 Python Workers ASGI 下的兼容性以实际部署为准，若不可用，题库增减仍走本地导入后用 `seed.sql` 同步。
- 本地版不受云端改造影响，`python -m uvicorn app.main:app` 仍可正常局域网使用。
