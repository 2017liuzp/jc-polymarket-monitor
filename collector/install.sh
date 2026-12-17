#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
[[ "$(id -u)" != 0 && "$PWD" = "$HOME/bf43" ]] || { echo '请使用普通用户安装到 ~/bf43'; exit 1; }
sudo apt-get update
sudo apt-get install -y python3-venv fonts-noto-cjk
python3 -m venv "$HOME/.bf43-venv"
py="$HOME/.bf43-venv/bin/python"
"$py" -m pip install 'playwright>=1.51,<2'
"$py" -m playwright install --with-deps chromium
BF43_TEST_BROWSER=1 "$py" -m unittest discover -s tests -p test_collector.py
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/bf43.service <<'UNIT'
[Unit]
Description=BFindex snapshot
[Service]
Type=oneshot
WorkingDirectory=%h/bf43
ExecStart=%h/.bf43-venv/bin/python %h/bf43/collector/run.py timer
TimeoutStartSec=4min
MemoryMax=800M
UMask=0077
UNIT
cat > ~/.config/systemd/user/bf43.timer <<'UNIT'
[Unit]
Description=Check BFindex collection schedule
[Timer]
OnCalendar=*-*-* *:00/5:00
AccuracySec=15s
[Install]
WantedBy=timers.target
UNIT
systemctl --user daemon-reload
echo '本地模拟测试完成，尚未登录或启用定时器。'
