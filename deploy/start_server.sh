#!/usr/bin/env bash
# 自用刷题网站 · Linux 手动前台启动脚本（排错用）
# 正式常驻请用 deploy/self-quiz-app.service（systemd），见 DEPLOY_SERVER.md
set -euo pipefail

# 切到工程根目录（本脚本位于 deploy/ 下）
cd "$(dirname "$0")/.."

# 1. 创建虚拟环境（首次）
if [ ! -d ".venv" ]; then
    python3 -m venv .venv
fi

# 2. 激活虚拟环境并安装依赖
# shellcheck disable=SC1091
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt

# 3. 前台启动，监听所有网卡的 8000 端口（不加 --reload，生产模式）
exec uvicorn app.main:app --host 0.0.0.0 --port 8000
