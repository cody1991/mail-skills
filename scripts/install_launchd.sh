#!/usr/bin/env bash
set -euo pipefail

LABEL="com.local.mail-digest"
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PLIST_PATH="$HOME/Library/LaunchAgents/${LABEL}.plist"
LOG_DIR="${PROJECT_DIR}/logs"
PYTHON_BIN="$(command -v python3)"

INTERVAL=3600
ACTION="install"

while [[ $# -gt 0 ]]; do
  case "$1" in
    uninstall)
      ACTION="uninstall"
      shift
      ;;
    --interval)
      INTERVAL="$2"
      shift 2
      ;;
    *)
      echo "未知参数: $1"
      echo "用法: $0 [--interval 3600] | uninstall"
      exit 1
      ;;
  esac
done

if [[ "$ACTION" == "uninstall" ]]; then
  launchctl bootout "gui/$(id -u)" "$PLIST_PATH" 2>/dev/null || true
  rm -f "$PLIST_PATH"
  echo "已卸载定时任务: $LABEL"
  exit 0
fi

mkdir -p "$HOME/Library/LaunchAgents" "$LOG_DIR"

cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>-m</string>
    <string>mail_digest</string>
    <string>sync</string>
    <string>--hours</string>
    <string>1</string>
    <string>--auto-window</string>
    <string>--notify</string>
    <string>--limit</string>
    <string>100</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${PROJECT_DIR}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PYTHONPATH</key>
    <string>${PROJECT_DIR}/src</string>
    <key>PYTHONIOENCODING</key>
    <string>utf-8</string>
  </dict>
  <key>StartInterval</key>
  <integer>${INTERVAL}</integer>
  <key>RunAtLoad</key>
  <false/>
  <key>StandardOutPath</key>
  <string>${LOG_DIR}/launchd.out.log</string>
  <key>StandardErrorPath</key>
  <string>${LOG_DIR}/launchd.err.log</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)" "$PLIST_PATH" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH"

echo "已安装定时同步通知任务（每 ${INTERVAL} 秒运行一次）: ${PLIST_PATH}"
echo "立即手动触发一次测试: launchctl kickstart -k gui/$(id -u)/${LABEL}"
echo "查看日志: tail -f ${LOG_DIR}/launchd.out.log ${LOG_DIR}/launchd.err.log"
