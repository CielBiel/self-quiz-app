# 手机连接测试教程（同一 Wi-Fi · 命令行版）

本教程面向「手机和电脑连同一个普通 Wi-Fi，用手机浏览器访问电脑上的刷题网站」场景，主推 PowerShell 命令行启动。

## 一、当前可访问地址（先看这里）

- 电脑后端已在 `0.0.0.0:8000` 运行。
- 电脑当前局域网 IP：`10.175.103.117`。
- 手机连上**同一个 Wi-Fi** 后，浏览器打开：

  ```
  http://10.175.103.117:8000
  ```

- 登录密码：`admin123`。

> IP 会随网络变化，换 Wi-Fi、重启路由器或电脑后请按第四节的方法重新查。

## 二、原理一句话

后端跑在电脑上，手机通过 Wi-Fi 局域网访问「电脑的 IP + 8000 端口」。因此需要两点：后端监听 `0.0.0.0`（不能只听 `127.0.0.1`）；Windows 防火墙放行入站 TCP 8000。

## 三、命令行启动步骤（PowerShell）

### 1. 打开 PowerShell

开始菜单搜索「PowerShell」并打开，默认提示符类似 `PS C:\Users\Ciel>`。

### 2. 进入工程目录（最容易漏的一步）

```powershell
cd "D:\Git\Storage\Web development\self-quiz-app"
```

进入后用下面命令确认目录里有 `app` 文件夹、`requirements.txt`、`run_local.bat`：

```powershell
dir
```

> 截图里 `requirements.txt` 找不到、`No module named 'app'` 两类报错，都是因为**没先进入这个目录**就在外面执行了命令。

### 3.（仅首次）安装依赖

依赖已经装好时可跳过；如需重装：

```powershell
python -m pip install -r requirements.txt
```

### 4. 启动后端

```powershell
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

启动成功后控制台会打印类似内容：

```
------------------------------------------
刷题服务已启动：
  本机访问：  http://127.0.0.1:8000
  局域网/手机：http://10.175.103.117:8000
------------------------------------------
INFO:     Uvicorn running on http://0.0.0.0:8000 (Press CTRL+C to quit)
```

**这个 PowerShell 窗口不能关**，关掉服务就停了。需要停止服务时按 `Ctrl+C`。

### 5. 确认电脑 IP

优先看启动日志里「局域网/手机」那一行；也可以用下面任一命令查询：

```powershell
ipconfig
# 看 WLAN 适配器的「IPv4 地址」
```

```powershell
Get-NetIPAddress -AddressFamily IPv4
# 排除 127.* 和 169.254.* 后剩下的局域网地址
```

### 6. 手机访问

1. 手机连上和电脑**同一个 Wi-Fi**（不要用移动数据）。
2. 手机浏览器地址栏输入 `http://<电脑IP>:8000`，例如：

   ```
   http://10.175.103.117:8000
   ```

3. 输入密码 `admin123` 登录，即可答题、背题、左右滑动翻题。

## 四、常见报错对照表

| 现象 / 报错 | 原因 | 解决办法 |
| --- | --- | --- |
| `Could not open requirements file: [Errno 2] No such file or directory: 'requirements.txt'` | 没进工程目录就装依赖 | 先 `cd "D:\Git\Storage\Web development\self-quiz-app"`，再执行 pip 命令 |
| `ModuleNotFoundError: No module named 'app'` | 没进工程目录就启动 uvicorn | 先 `cd "D:\Git\Storage\Web development\self-quiz-app"`，再启动 uvicorn |
| 手机浏览器一直转圈 / 连接超时 | 不在同一 Wi-Fi、IP 填错、防火墙拦截或 AP 隔离 | 按第五节顺序排查 |
| 页面能打开，但提示未登录 / 401 | 还没登录 | 输入密码 `admin123` |
| 换了网络后手机打不开 | 电脑 IP 变了 | 重新 `ipconfig` 查 IP，手机用新地址访问 |

## 五、手机连不上的排查顺序

1. **同一网络**：确认手机和电脑连的是同一个 Wi-Fi；手机没在用移动数据，电脑没插网线走另一段网络。
2. **IP 核对**：在电脑重新 `ipconfig` 查 WLAN 的 IPv4，和手机地址栏里填的逐位核对。
3. **防火墙放行 8000**：用**管理员身份**打开 PowerShell，先检查规则是否存在：

   ```powershell
   Get-NetFirewallRule -DisplayName 'Quiz App 8000'
   ```

   若没有，添加入站放行规则：

   ```powershell
   New-NetFirewallRule -DisplayName 'Quiz App 8000' -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow -Profile Any
   ```

4. **AP 隔离 / 访客网络**：部分路由器或访客 Wi-Fi 会禁止设备互访。若开了客户端隔离，关掉它，或换到主网络再试。
5. **先在电脑自测**：电脑浏览器打开 `http://127.0.0.1:8000` 能正常打开，说明后端本身没问题，问题只在手机到电脑的网络互通上。

## 六、补充说明

- **省事启动方式**：以后不想敲命令，可直接双击工程目录里的 `run_local.bat`，脚本会自动切到工程目录并以 `0.0.0.0:8000` 启动。
- **数据互通**：手机和电脑访问同一个后端，做题记录、错题、收藏保持一致。
- **安全提醒**：只在可信的家庭 / 宿舍 Wi-Fi 使用，不要在公共开放 Wi-Fi 上暴露该服务。
- **备用（安卓 USB）**：不依赖 Wi-Fi 时，开启 USB 调试后电脑执行 `adb reverse tcp:8000 tcp:8000`，手机浏览器访问 `http://127.0.0.1:8000`。
