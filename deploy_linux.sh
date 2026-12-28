#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$PROJECT_DIR/.venv"
PYTHON_BIN="$VENV_DIR/bin/python"
LOG_FILE="$PROJECT_DIR/monitor.log"
CRON_TAG="# openreview-qq-notifier"
CRON_SCHEDULE="${CRON_SCHEDULE:-*/10 * * * *}"

echo "==> 项目目录: $PROJECT_DIR"

if ! command -v python3 >/dev/null 2>&1; then
  echo "[ERROR] 未找到 python3，请先安装 Python 3.9+ 或激活 conda 环境后再运行。"
  exit 1
fi

if [ ! -d "$VENV_DIR" ]; then
  echo "==> 创建虚拟环境 .venv..."
  python3 -m venv "$VENV_DIR"
fi

echo "==> 安装依赖..."
"$PYTHON_BIN" -m pip install -q --upgrade pip
"$PYTHON_BIN" -m pip install -q -r "$PROJECT_DIR/requirements.txt"

if [ ! -f "$PROJECT_DIR/.env" ]; then
  cp "$PROJECT_DIR/.env.example" "$PROJECT_DIR/.env"
  chmod 600 "$PROJECT_DIR/.env"
  echo ""
  echo "[下一步] 已生成 .env 文件并设为仅本人可读 (chmod 600)。"
  echo "请先编辑填写你的 OpenReview 账号和 QQ 邮箱授权码："
  echo "  nano $PROJECT_DIR/.env"
  echo "填好后再重新执行一次："
  echo "  bash $PROJECT_DIR/deploy_linux.sh"
  exit 0
fi

chmod 600 "$PROJECT_DIR/.env"

echo "==> 写入 crontab 定时任务（服务器重启/维护后会自动恢复，无需手动重启）..."
CRON_CMD="$CRON_SCHEDULE cd \"$PROJECT_DIR\" && \"$PYTHON_BIN\" \"$PROJECT_DIR/monitor.py\" >> \"$LOG_FILE\" 2>&1 $CRON_TAG"

# 移除旧的同名条目后重新写入，避免重复
(crontab -l 2>/dev/null | grep -v "$CRON_TAG" || true; echo "$CRON_CMD") | crontab -

echo ""
echo "[OK] 部署完成！当前定时任务："
crontab -l | grep "$CRON_TAG"
echo ""
echo "建议立刻手动跑一次测试："
echo "  $PYTHON_BIN $PROJECT_DIR/monitor.py --test-email   # 测试 QQ 邮箱发信"
echo "  $PYTHON_BIN $PROJECT_DIR/monitor.py                # 首次运行并初始化"
echo "查看运行日志："
echo "  tail -f $LOG_FILE"
