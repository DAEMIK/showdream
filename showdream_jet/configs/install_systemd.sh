#!/usr/bin/env bash
set -euo pipefail

SERVICE_FILE=/etc/systemd/system/showdream.service
ENV_FILE=/home/b104/showdream/configs/.env

# 서비스 유닛 설치
sudo cp "$(dirname "$0")/showdream.service" "$SERVICE_FILE"

# 환경파일 없으면 샘플 생성(원하면 수정)
if [ ! -f "$ENV_FILE" ]; then
  sudo tee "$ENV_FILE" >/dev/null <<'EOF'
EOF
fi

# 서비스 활성화/시작
sudo systemctl daemon-reload
sudo systemctl enable showdream.service
sudo systemctl restart showdream.service
systemctl status showdream.service --no-pager


