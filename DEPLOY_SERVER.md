# 部署到国内云服务器指南（FastAPI + SQLite）

本项目为 Python + FastAPI + SQLite 单用户刷题站。后端常驻一台国内云服务器，手机流量 / 电脑通过公网地址访问；做题记录（错题、收藏、进度、正确率）和题库都存在服务器的 SQLite 文件里，多端共享；网页端可直接编辑 / 删除题目、上传 Word 导入新题。

> 仓库里不包含任何云端 Serverless 适配代码；本指南是唯一的公网部署方式。本地局域网运行见 README.md 与 MOBILE_GUIDE.md。

---

## 一、为什么需要一台服务器

刷题界面（答题、背题、答题卡、错题本）是前端页面，但题库、判分、做题记录都要靠后端接口读写数据库。GitHub / GitHub Pages 只能放静态文件，不会运行 Python 后端，所以从仓库链接进去只能看到 README 文档。要做到「点链接直接刷题、记录存云端、能在线改题」，必须有一个常驻运行后端的服务器。

## 二、服务器选型建议

### 2.1 厂商与配置

| 项 | 建议 |
| --- | --- |
| 厂商 | 腾讯云轻量应用服务器 / 阿里云轻量应用服务器 / 华为云耀云服务器，学生或新人优惠价优先 |
| 配置 | 1 核 CPU、1 GB 内存、20 GB 系统盘即可；带宽 3 M 足够（纯文本 + 小页面） |
| 地域 | 自用优先选离自己近的中国大陆节点；若暂时不做备案，见 2.3 |
| 操作系统 | Ubuntu 22.04 LTS（本文命令基于 apt / Python 3，其余 Debian 系同理） |
| 费用 | 新人 / 学生活动价通常几十元一年起；标准价约百元上下一年，以厂商页面为准 |

### 2.2 域名与备案（重要，先读）

- **中国大陆地域 + 域名走 80 / 443 端口对外提供网站服务，需要 ICP 备案**：域名先完成实名认证，再通过服务器厂商提交备案，周期通常 1～3 周，期间网站不能用域名访问。
- 备案下来之前，可以先用 `http://公网IP:8000` 临时访问（IP+端口自用一般不触发备案）。
- **不想备案**：可选中国香港 / 海外轻量节点，域名直接解析即可，无需备案；但到大陆手机流量的访问速度和稳定性较差，可能出现慢、打不开，需自行权衡。
- 后续买域名后，在域名服务商处添加一条 **A 记录**，把域名（或 `www` 子域）指向服务器公网 IP。

### 2.3 购买时注意

- 镜像选 **Ubuntu 22.04 LTS**，不要选带付费面板的镜像（本项目命令行即可，不需要宝塔等面板）。
- 买完记录：**公网 IP、登录用户名（Ubuntu 镜像默认 root 或 ubuntu）、登录密码或 SSH 密钥**。
- 安全组先保持默认，放行端口在第 6 步配置。

---

## 三、首次部署步骤

以下命令在服务器终端执行（控制台 Web 终端，或本机 SSH 登录）。

### 3.1 系统更新与基础依赖

```bash
apt update
apt install -y python3 python3-venv python3-pip git nginx
```

### 3.2 上传代码

**方式一：Git 拉取（私有仓库用个人访问令牌）**

```bash
mkdir -p /opt
cd /opt
git clone https://<你的GitHub令牌>@github.com/CielBiel/self-quiz-app.git
# 克隆后目录为 /opt/self-quiz-app
```

> 没有令牌时，在 GitHub → Settings → Developer settings → Personal access tokens 生成一个有 `repo` 权限的令牌。

**方式二：本地打包上传**

本地把仓库打包（排除 `.venv`、`data`、`__pycache__`），用 scp / 控制台上传到服务器 `/opt` 后解压，目录命名为 `/opt/self-quiz-app`。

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

### 3.4 灌入题库（二选一）

服务器初始是空库，两种方式任选其一。

**方式 A：直接上传现成 SQLite 数据库**

把本地的 `quiz.db` 上传到服务器工程目录的 `data/` 下：

```bash
mkdir -p /opt/self-quiz-app/data
# 用 scp 从本地上传（在本地电脑执行）：
# scp ./quiz.db root@<服务器IP>:/opt/self-quiz-app/data/quiz.db
```

上传后确认文件归属与读写权限：

```bash
chown -R root:root /opt/self-quiz-app/data
chmod 644 /opt/self-quiz-app/data/quiz.db
```

**方式 B：上传 Word 题库重新解析导入**

1. 把 `.docx` 题库放到工程根目录 `/opt/self-quiz-app/`（例如 `毛概题库.docx`）。
2. 编辑 `import_sample.py`，确认里面的 `DOCX` 文件名与实际一致，`deck_name` 为题库名称。
3. 在虚拟环境下执行导入：

```bash
cd /opt/self-quiz-app
source .venv/bin/activate
python import_sample.py
```

终端会打印解析 / 导入 / 跳过重复的统计；有警告（缺答案、题干为空等）按提示回看源文件。

### 3.5 手动验证（排错用）

先用前台脚本跑一次，确认页面和接口正常：

```bash
bash deploy/start_server.sh
```

服务器本机自检：

```bash
curl http://127.0.0.1:8000/api/health
# 应返回 {"ok":true}
```

验证无误后 `Ctrl+C` 退出，再用下一步的 systemd 常驻。

### 3.6 配置 systemd 常驻服务

1. 复制服务单元到 systemd 目录：

```bash
cp /opt/self-quiz-app/deploy/self-quiz-app.service /etc/systemd/system/self-quiz-app.service
```

2. 若代码目录、端口或运行用户与默认不同，先编辑对齐：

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

### 3.7 放行端口

- **厂商控制台安全组**：添加入站规则放行 TCP `8000`（IP 直连用）、`80` / `443`（域名反代用）；SSH `22` 建议只放自己常用 IP。
- **服务器本机防火墙**（若启用 ufw）：

```bash
ufw allow 8000/tcp
ufw allow 80/tcp
ufw allow 443/tcp
ufw allow 22/tcp
ufw reload
```

### 3.8 临时访问（备案前）

浏览器打开：

```
http://<服务器公网IP>:8000
```

初始密码 `admin123`，登录后**第一时间在设置里改成自己的密码**。手机移动流量、电脑任意网络都应能打开；错题、收藏、进度都存在服务器 `data/quiz.db`。

---

## 四、接入域名（备案通过后可选）

### 4.1 Nginx 反向代理

备案通过、域名 A 记录已指向服务器 IP 后，用 Nginx 把 80 端口转发到本机 8000：

```bash
nano /etc/nginx/sites-available/self-quiz-app
```

写入：

```nginx
server {
    listen 80;
    server_name 你的域名 www.你的域名;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

启用并重载：

```bash
ln -s /etc/nginx/sites-available/self-quiz-app /etc/nginx/sites-enabled/
nginx -t
systemctl reload nginx
```

此时可把 systemd 单元里 uvicorn 的 `--host` 改为 `127.0.0.1`，只监听本机，对外只暴露 Nginx。

### 4.2 HTTPS 证书（可选）

域名备案通过后，可用 certbot 申请免费证书：

```bash
apt install -y certbot python3-certbot-nginx
certbot --nginx -d 你的域名 -d www.你的域名
```

证书自动续期；之后用 `https://你的域名` 访问。

---

## 五、日常维护

### 5.1 备份题库与做题记录

所有数据都在 `data/quiz.db` 一个文件里。定期从服务器下载即完成备份：

```bash
# 本地电脑执行（示例）：把数据库拉到本地
scp root@<服务器IP>:/opt/self-quiz-app/data/quiz.db ./quiz-backup-$(date +%F).db
```

更新代码或重装前，先备份这个文件。

### 5.2 更新代码

```bash
cd /opt/self-quiz-app
git pull
source .venv/bin/activate
pip install -r requirements.txt   # 依赖有变化时执行
systemctl restart self-quiz-app
```

### 5.3 在线维护题库

- 答题页点「✏️ 编辑」可改题型、题干、选项、答案、解析；编辑页可删除本题（选项与记录级联删除）。
- 网页端登录后可上传 Word（`POST /api/import`）解析入库；也可在服务器上用 `python import_sample.py` 批量导入。
- 前端页面改了 `app/static/index.html`：重启服务后，手机端仍旧页面就强刷或清缓存。

---

## 六、安全注意

- 公网暴露后务必修改默认密码 `admin123`；不要把弱口令长期挂在公网。
- 只放行必要端口：应用 `8000`、Web `80/443`、SSH `22`；SQLite 不对公网开放。
- 本项目为单用户自用，未做多人权限与高并发加固；不要在公共不可信网络暴露管理接口。

## 七、常见问题排查

| 现象 | 排查方向 |
| --- | --- |
| 手机 / 电脑打不开 `http://IP:8000` | ① 服务是否 `active (running)`；② 厂商安全组是否放行 TCP 8000；③ 本机 ufw 是否放行；④ 服务器 `curl 127.0.0.1:8000` 是否正常 |
| 浏览器超时、本机 curl 也不通 | 服务没起来或端口被占用：看 `journalctl -u self-quiz-app -n 100`，确认 8000 未被其他进程占用 |
| 能打开页面但提示未登录 / 401 | 先在登录页输密码登录；前端自动带 token，退出后重新登录即可 |
| 导入题库后题数不对 | 看 `import_sample.py` 输出的 warnings；缺答案 / 题干为空的题回源 Word 核对；重复题干自动跳过 |
| 域名打不开但 IP:8000 正常 | 检查域名 A 记录是否指向服务器 IP、备案是否通过、Nginx 配置与 80 端口放行 |
| 改了页面没生效 | 强刷 / 清缓存；确认 `git pull` 后已 `systemctl restart` |
| 重启服务器后站点没起来 | 确认 `systemctl enable self-quiz-app` 已执行（开机自启）；`systemctl status` 看报错 |

## 八、形态对照

| 项 | 本云服务器方案 | 本地局域网版 |
| --- | --- | --- |
| 数据库 | SQLite 文件 `data/quiz.db`（云端常驻） | SQLite 文件（本机） |
| 访问方式 | 公网 IP / 域名，手机流量可用 | 仅同一 Wi-Fi / 热点局域网 |
| 记录保存 | 存服务器，多端共享 | 存本机 |
| 在线改题 / 导入 | 支持 | 支持（本机浏览器访问本机后端） |
| 电脑是否常开 | 不需要 | 需要 |
