#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="/home/b104/showdream"
LOG_DIR="$PROJECT_DIR/logs"
VENV_DIR="$PROJECT_DIR/.venv/bin/python"

mkdir -p "$LOG_DIR"
cd "$PROJECT_DIR"

# 1) 버튼 런타임 먼저 백그라운드 가동
nohup "$VENV" -m showdream.scripts.run_button \
  >> "$LOG_DIR/run_button.out" 2>&1 &

# 2) main은 포그라운드로 실행(시스템드가 감시)
exec "$VENV" -m showdream.src.main

