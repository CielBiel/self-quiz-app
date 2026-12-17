# 自用刷题工具（无广告版）

对标「考试宝」的自用题库刷题网站，去掉广告、会员、付费解析等商业模块。
技术栈：Python + FastAPI + SQLite + 原生 HTML/CSS/JS（手机竖版）。

## 功能

- **密码登录**：单用户简单口令登录，密码哈希存储。
- **题库管理**：多题库列表，显示题量与来源。
- **练习模式**：顺序练习、随机练习（前端打乱顺序）、易错题（错题本汇总页，按题型分组进入）、收藏题、答题卡网格。
- **模拟考试**：按题型分别抽题，可设每题分值、考试倒计时、及格分数与选项乱序；交卷后本地判分，展示得分、是否及格与逐题回顾；考试独立判分，不写入平时错题本与统计。
- **自动判分**：单选 / 多选 / 判断自动判对错；简答 / 论述显示参考答案，不自动判分。
- **错题与收藏**：答错自动进错题本；在任意练习中连续答对达到设置次数（默认 3，可在设置中改为 0~10，0 表示不移除）后自动移出，中途答错一次连续计数清零；可收藏重点题；宫格易错题、收藏题入口以角标显示当前数量，错题本汇总页按单选 / 多选 / 判断 / 简答·论述分组列出。
- **统计与答题卡**：每题作答次数、正确率；答题卡用实色圆展示——绿底白字对、红底白字错、白底未答。
- **背题模式**：答题页可切换到「背题」，直接亮出正确答案与解析，选项锁定不可点，纯观看、不计入做题记录。
- **题目编辑 / 删除**：答题页「✏️ 编辑」可改题型、题干、选项、答案、解析；编辑页可删除本题（选项与记录级联删除）。
- **翻题手势**：答题 / 背题页支持触屏左右滑动、电脑鼠标拖拽、键盘左右方向键翻题；左滑下一题、右滑上一题。
- **重新练习**：答题卡页「重新练习」只重置本轮界面进度（答题卡回白、计数归零），后端错题本、收藏与累计次数均保留不清，不影响其他练习模式。
- **设置**：错题自动移出阈值（连续答对几次）读写后端并持久化；答对自动跳转、选项乱序、答题音效、主题模式、字体大小为界面预留。

## 目录结构

已入库到 GitHub 的文件：

```
self-quiz-app/
├── app/
│   ├── main.py          # 后端入口、路由与静态页面托管
│   ├── database.py       # SQLite 连接与建表
│   ├── auth.py          # 密码登录与 token 校验
│   ├── parser.py        # Word 题库解析规则
│   ├── importer.py      # 题目入库（含去重）
│   ├── answer_service.py # 判分与做题记录
│   └── static/
│       └── index.html    # 前端单页（登录/题库/答题/背题/答题卡/编辑/设置）
├── deploy/
│   ├── self-quiz-app.service  # Linux systemd 常驻服务单元（云服务器）
│   └── start_server.sh        # Linux 手动前台启动脚本（排错用）
├── worker/              # Cloudflare Workers + D1 备选形态（见 DEPLOY_CLOUDFLARE.md）
├── scripts/
│   └── export_d1_sql.py # 本地题库导出为 D1 种子 SQL
├── data/quiz.db         # 数据库文件（运行后生成，不进仓库）
├── requirements.txt     # 依赖清单
├── run_local.bat        # Windows 局域网监听启动脚本
├── MOBILE_GUIDE.md      # 手机连接测试详细教程（命令行步骤 + 报错对照 + 排查）
├── DEPLOY_SERVER.md     # 国内云服务器部署指南（推荐主用）
├── DEPLOY_CLOUDFLARE.md # Cloudflare Workers + D1 备选部署指南
└── import_sample.py     # 命令行导入题库样例脚本
```

> 本地临时调试脚本（`check_db.py` / `dry_run.py` / `smoke_test.ps1`）仅用于本地排查，**不提交仓库**。

## 本地运行

1. 安装依赖：
   ```
   python -m pip install -r requirements.txt
   ```
2. 启动后端（同时托管前端页面）：
   ```
   cd self-quiz-app
   python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
   ```
   - Windows 也可直接双击 `run_local.bat`，以局域网监听模式启动。
3. 电脑浏览器打开 `http://127.0.0.1:8000`。
4. 启动后控制台会打印本机与局域网访问地址，例如：
   ```
   刷题服务已启动：
     本机访问：  http://127.0.0.1:8000
     局域网/手机：http://10.175.103.117:8000
   ```

## 手机测试（普通 Wi-Fi / 手机热点）

手机和电脑处于**同一局域网**即可真机验证答题、背题、滑动翻题。完整命令行步骤、报错对照与排查顺序见 [MOBILE_GUIDE.md](MOBILE_GUIDE.md)。

### 方式一：连同一个普通 Wi-Fi

1. 手机、电脑连同一个 Wi-Fi。
2. 启动后端（见上一节），监听 `0.0.0.0:8000`。
3. 看启动日志里的「局域网/手机」地址，或在电脑运行 `ipconfig` / `Get-NetIPAddress -AddressFamily IPv4` 查 WLAN 的 IPv4。
4. 手机浏览器打开 `http://<电脑IP>:8000`，用密码 `admin123` 登录。

### 方式二：手机开热点，电脑连热点

1. 手机打开「设置 → 个人热点 / 移动热点」，设好热点名称和密码并开启。
2. 电脑 WLAN 列表里连上这个手机热点。
3. 启动后端（双击 `run_local.bat`，或用上面的 uvicorn 命令）；启动日志会直接打印「局域网/手机：http://<IP>:8000」。
4. 手机浏览器打开该地址，密码 `admin123` 登录即可。

### 注意事项

- 电脑 IP 由路由器 / 热点 DHCP 分配，重启电脑或热点后可能变化，变了就重新看启动日志或 `ipconfig`。
- 仅在可信的家庭 / 宿舍 / 个人热点使用，不要在公共开放 Wi-Fi 上暴露该服务。
- 手机和电脑访问同一个后端，做题记录、错题、收藏互通。
- 访问本机后端不消耗手机移动数据；若手机连热点后打不开，依次检查：防火墙是否放行入站 TCP 8000、热点是否开启了「禁止设备互访 / AP 隔离」、电脑 IP 是否填错。

备用：安卓 USB 调试（不依赖 Wi-Fi）。开启 USB 调试后，电脑执行 `adb reverse tcp:8000 tcp:8000`，手机浏览器访问 `http://127.0.0.1:8000`。

## 公网部署（国内手机 / 电脑直连，推荐）

要在外网用手机流量或任意网络访问，把后端部署到一台**国内轻量云服务器**，通过 `http://公网IP:8000` 直连，不需要代理、不需要域名。选型建议、初始化、导入题库、systemd 常驻、安全组放行、备份与排错见 [DEPLOY_SERVER.md](DEPLOY_SERVER.md)。

> Cloudflare Workers + D1 形态（`worker/`）作为备选保留，步骤见 [DEPLOY_CLOUDFLARE.md](DEPLOY_CLOUDFLARE.md)；其默认域名 `*.workers.dev` 在国内网络易被 DNS 污染 / 连接重置，手机无代理时可能打不开，国内直连优先用云服务器方案。

## 默认登录密码

- 初始密码：`admin123`（哈希存储，后续可在设置中修改）。公网部署后请第一时间改密码。

## 导入题库

- 网页端：登录后调用上传接口 `POST /api/import`（上传 .docx）。
- 命令行：运行 `python import_sample.py` 导入指定 Word 文件。
- 解析规则：题干「数字.」开头；选项「A.」开头；客观题「【答案】X」；主观题「参考答案/参考要点：」后为答案正文。

## 后端接口概览

除健康检查与登录外，其余接口均需在请求头带 `Authorization: Bearer <token>`（登录接口返回）。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 健康检查 |
| POST | `/api/login` | 密码登录，返回 token |
| GET | `/api/decks` | 全部题库及题量 |
| GET | `/api/decks/{deck_id}/questions?mode=order\|wrong\|favorite` | 题库题目列表（顺序 / 错题 / 收藏） |
| GET | `/api/questions/{question_id}` | 单题详情 |
| PUT | `/api/questions/{question_id}` | 保存题目编辑（题型/题干/选项/答案/解析） |
| DELETE | `/api/questions/{question_id}` | 删除题目 |
| POST | `/api/questions/{question_id}/answer` | 提交作答，返回判分与统计 |
| POST | `/api/questions/{question_id}/favorite` | 切换收藏 |
| GET | `/api/decks/{deck_id}/sheet` | 答题卡每题对错状态 |
| GET | `/api/decks/{deck_id}/stats` | 错题/收藏总数，及错题按题型分组数量 |
| POST | `/api/decks/{deck_id}/reset` | 清空本套作答记录（保留收藏，备用；前端重练不再调用） |
| GET | `/api/settings` | 读取设置项（敏感键不下发） |
| PUT | `/api/settings` | 保存设置项 |
| POST | `/api/import` | 上传 Word 题库并解析入库 |

## 数据同步说明

做题记录（错题、收藏、进度、正确率）都写入后端数据库。
手机、电脑访问**同一个后端地址**即可读到一致数据；公网使用时，国内云服务器方案见 [DEPLOY_SERVER.md](DEPLOY_SERVER.md)，Cloudflare 备选方案见 [DEPLOY_CLOUDFLARE.md](DEPLOY_CLOUDFLARE.md)。

## 后续可扩展

- 语音读题（前端语音按钮目前为占位提示）。
- 其余设置开关（自动跳转、音效、主题、字体）接入后端并持久化；选项乱序开关真正生效。
