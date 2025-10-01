#!/usr/bin/env bash
set -euo pipefail

SERVICE_FILE=/etc/systemd/system/showdream.service
ENV_FILE=/home/b104/showdream/configs/.env

# 서비스 유닛 설치
sudo cp "$(dirname "$0")/showdream.service" "$SERVICE_FILE"

# 환경파일 없으면 샘플 생성(원하면 수정)
if [ ! -f "$ENV_FILE" ]; then
  sudo tee "$ENV_FILE" >/dev/null <<'EOF'
DEVICE_ID=b910ff0ba8be2dda
LIVEKIT_URL=wss://i13b104.p.ssafy.io/livekit
TOKEN_API_URL=https://i13b104.p.ssafy.io/api/livekit/token/publisher
DEVICE_INIT_URL=https://i13b104.p.ssafy.io/api/devices/init/raw
BUTTON_GPIO=17
JETSON_IP=192.168.137.188
JETSON_PORT=5005
EOF
fi

# 서비스 활성화/시작
sudo systemctl daemon-reload
sudo systemctl enable showdream.service
sudo systemctl restart showdream.service
systemctl status showdream.service --no-pager

