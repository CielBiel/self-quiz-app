# 部署到国内云服务器指南（FastAPI + SQLite，IP+端口直连）

本项目有两套可运行形态：

- **国内云服务器版（推荐主用）**：`app/` + SQLite 文件，`uvicorn` 跑在国内轻量云服务器上，手机流量 / 电脑直连 `http://公网IP:8000`，不依赖代理、不依赖域名。
- **Cloudflare Workers + D1 版（备选）**：`worker/`，见 [DEPLOY_CLOUDFLARE.md](DEPLOY_CLOUDFLARE.md)。其默认域名 `*.workers.dev` 在国内网络会被 DNS 污染 / 连接重置，手机无代理时打不开，仅作备选保留。

两套形态共用同一份前端 `app/static/index.html`，后端接口路径一致。

---

## 一、为什么选国内云服务器

- 自用单用户、269 题左右、纯文本页面，对服务器配置要求很低。
- 国内服务器公网 IP 直连，手机移动流量和电脑都能打开，不需要代理、不需要域名。
- 数据库就是工程目录下的 `data/quiz.db` 文件，备份即复制这个文件。

## 二、服务器选型建议

### 2.1 厂商与配置

| 项 | 建议 |
| --- | --- |
| 厂商 | 腾讯云轻量应用服务器 / 阿里云轻量应用服务器 / 华为云耀云服务器，学生或新人优惠价优先 |
| 配置 | 1 核 CPU、1 GB 内存、20 GB 系统盘即可；带宽 3 M 足够（纯文本 + 小页面） |
| 地域 | 选离自己较近的中国大陆节点（如西北、北京）；手机流量访问主要看 BGP 带宽，各节点都能用 |
| 操作系统 | Ubuntu 22.04 LTS（本文命令基于 apt / Python 3，其余 Debian 系同理） |
| 费用 | 新人 / 学生活动价通常几十元一年起；标准价约百元上下一年，以厂商页面为准 |

### 2.2 关于备案

- 本次只通过 **IP + 自定义端口**（`http://IP:8000`）自用访问、不绑域名，一般**不需要 ICP 备案**。
- 后续若绑定自有域名并走 80 / 443 端口对外提供网站服务，中国大陆地域通常需要先备案；届时再单独处理。

### 2.3 购买时注意

- 镜像选 **Ubuntu 22.04 LTS**，不要选带面板的收费镜像（本项目命令行即可，不需要宝塔等面板）。
- 买完后在控制台记录：**公网 IP、登录用户名（Ubuntu 镜像默认 root 或 ubuntu）、登录密码或 SSH 密钥**。
- 安全组 / 防火墙先保持默认，放行端口在第 7 步配置。

---

## 三、首次部署步骤

以下命令在服务器终端执行（用控制台 Web 终端，或本机 SSH 登录）。

### 3.1 系统更新与基础依赖

```bash
apt update
apt install -y python3 python3-venv python3-pip git
```

### 3.2 上传代码

**方式一：Git 拉取（私有仓库用个人访问令牌）**

仓库为私有仓库，clone 时用 GitHub 个人访问令牌（PAT）代替密码：

```bash
mkdir -p /opt
cd /opt
git clone https://<你的GitHub令牌>@github.com/CielBiel/self-quiz-app.git
# 克隆后目录为 /opt/self-quiz-app
```

> 没有令牌时，先在 GitHub → Settings → Developer settings → Personal access tokens 生成一个有 `repo` 权限的令牌。

**方式二：本地打包上传**

在本地把仓库打包（排除 `.venv`、`data`、`__pycache__`），用 scp / 控制台上传到服务器 `/opt` 后解压，目录命名为 `/opt/self-quiz-app`。

确认目录结构：

```bash
ls /opt/self-quiz-app
# 应能看到 app/、requirements.txt、import_sample.py、deploy/ 等
```

### 3.3 创建虚拟环境并安装依赖

```bash
cd /opt/self-quiz-app
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### 3.4 导入 Word 题库

服务器上是空库，需要把题库 Word 文件传上来解析入库。

1. 把 `.docx` 题库文件放到工程根目录 `/opt/self-quiz-app/`（例如 `毛概题库.docx`）。
2. 编辑 `import_sample.py`，确认里面的 `DOCX` 文件名与实际一致，`deck_name` 为题库名称。
3. 在虚拟环境下执行导入：

```bash
cd /opt/self-quiz-app
source .venv/bin/activate
python import_sample.py
```

终端会打印解析 / 导入 / 跳过重复的统计；有警告（缺答案、题干为空等）按提示回看源文件。

> 也可以先启动服务，登录后在网页端上传 Word（`POST /api/import`），命令行导入只是更直观、便于核对统计。

### 3.5 手动验证（可选，排错用）

先用前台脚本跑一次，确认页面和接口正常：

```bash
bash deploy/start_server.sh
```

看到「刷题服务已启动」后，在服务器本机 `curl` 自检：

```bash
curl http://127.0.0.1:8000/api/health
# 应返回 {"ok":true}
```

验证无误后 `Ctrl+C` 退出，再用下一步的 systemd 常驻。

### 3.6 配置 systemd 常驻服务

1. 把服务单元复制到 systemd 目录：

```bash
cp /opt/self-quiz-app/deploy/self-quiz-app.service /etc/systemd/system/self-quiz-app.service
```

2. 若代码目录、端口或运行用户与默认不同，先编辑单元文件对齐：

```bash
systemctl edit --full self-quiz-app.service
```

3. 启用并启动：

```bash
systemctl daemon-reload
systemctl enable --now self-quiz-app
systemctl status self-quiz-app
```

状态显示 `active (running)` 即常驻成功。常用排查命令：

```bash
systemctl restart self-quiz-app      # 重启
systemctl stop self-quiz-app         # 停止
journalctl -u self-quiz-app -f       # 实时看日志
journalctl -u self-quiz-app -n 100   # 看最近 100 行日志
```

### 3.7 放行访问端口

应用监听 `8000` 端口，需要在两处放行：

1. **厂商控制台安全组 / 防火墙**：添加入站规则，放行 TCP `8000`，来源可先填 `0.0.0.0/0`（自用）；SSH `22` 建议只放自己常用 IP。
2. **服务器本机防火墙**（若启用了 ufw）：

```bash
ufw allow 8000/tcp
ufw allow 22/tcp
ufw reload
```

> 若厂商控制台已有安全组规则，本机 ufw 未启用可跳过第二条。

### 3.8 手机 / 电脑访问

浏览器打开：

```
http://<服务器公网IP>:8000
```

初始密码 `admin123`，登录后**第一时间在设置里改成自己的密码**。手机用移动流量、电脑用任意网络都应能打开；做题记录、错题、收藏都存在服务器的 `data/quiz.db`，多端共享。

---

## 四、日常维护

### 4.1 备份题库与做题记录

所有数据都在 `data/quiz.db` 一个文件里。定期从服务器下载该文件即完成备份：

```bash
# 本机执行（示例）：把数据库拉到本地
scp root@<服务器IP>:/opt/self-quiz-app/data/quiz.db ./quiz-backup-$(date +%F).db
```

更新代码或重装前，先备份这个文件。

### 4.2 更新代码

```bash
cd /opt/self-quiz-app
git pull
source .venv/bin/activate
pip install -r requirements.txt   # 依赖有变化时执行
systemctl restart self-quiz-app
```

### 4.3 题库增改

- 新增 / 调整题目：可在网页端编辑，或本地导入后把 `data/quiz.db` 备份回服务器；命令行批量导入沿用 3.4 节。
- 前端页面改了 `app/static/index.html`：重启服务后，手机端若仍旧页面，强刷或清浏览器缓存。

---

## 五、安全注意

- 公网暴露后务必修改默认密码 `admin123`；不要把弱口令长期挂在公网。
- 只放行必要端口：应用 `8000`、SSH `22`；数据库端口不对公网开放（SQLite 本就不对外）。
- 不要在公共不可信网络长期暴露管理接口；本项目为单用户自用，未做多人权限与高并发加固。
- 后续若接入域名 / HTTPS，建议用 Nginx 反向代理解 80 / 443 并申请证书；当前 IP+HTTP 直连仅适合自用。

## 六、常见问题排查

| 现象 | 排查方向 |
| --- | --- |
| 手机 / 电脑打不开 `http://IP:8000` | ① 服务是否 `active (running)`；② 厂商安全组是否放行 TCP 8000；③ 本机 ufw 是否放行；④ 服务器 `curl 127.0.0.1:8000` 是否正常 |
| 浏览器超时、本机 curl 也不通 | 服务没起来或端口被占用：看 `journalctl -u self-quiz-app -n 100`，确认 8000 未被其他进程占用 |
| 能打开页面但接口 401 | 先在登录页输密码登录；前端会自动带 token，退出后重新登录即可 |
| 导入题库后题数不对 | 看 `import_sample.py` 输出的 warnings；缺答案 / 题干为空的题需回源 Word 核对；重复题干会被自动跳过 |
| 改了页面没生效 | 强刷 / 清缓存；确认 `git pull` 后已 `systemctl restart` |
| 重启服务器后站点没起来 | 确认 `systemctl enable self-quiz-app` 已执行（开机自启）；`systemctl status` 看报错 |

## 七、与其他形态对照

| 项 | 国内云服务器版（本指南） | Cloudflare 备选版 |
| --- | --- | --- |
| 数据库 | SQLite 文件 `data/quiz.db` | Cloudflare D1 绑定 `DB` |
| 后端框架 | FastAPI + Uvicorn | Workers 原生 fetch 入口 |
| 访问方式 | `http://公网IP:8000` 直连 | `*.workers.dev`（国内易被阻断） |
| 域名 / 备案 | 不需要域名；IP+端口自用一般免备案 | 免费子域，无独立域名 |
| 数据留存 | 随服务器磁盘文件，需自行备份 | 存 D1 |
