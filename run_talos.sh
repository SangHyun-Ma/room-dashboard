#!/usr/bin/env bash
# Talos LIVE launcher (macOS / Linux)
# 사용법: ./run_talos.sh
set -e
cd "$(dirname "$0")"

VENV=".venv"
PY="$VENV/bin/python"

# 1) venv 준비
if [ ! -x "$PY" ]; then
  echo "[Talos] creating virtualenv..."
  python3 -m venv "$VENV"
fi

# 2) 의존성 설치 (최초 1회/변경 시)
echo "[Talos] installing dependencies..."
"$PY" -m pip install --quiet --upgrade pip
"$PY" -m pip install --quiet -r requirements.txt

# 3) ANTHROPIC_API_KEY (/report 음성·사진 보고용)
if [ -z "$ANTHROPIC_API_KEY" ]; then
  read -r -p "Enter ANTHROPIC_API_KEY (없으면 Enter, /report만 비활성): " ANTHROPIC_API_KEY
  export ANTHROPIC_API_KEY
fi

# 4) (선택) DB 접속정보 오버라이드 — 기본값은 talos_server.py 에 내장
# export TALOS_DB_HOST=101.79.20.218
# export TALOS_DB_USER=app_user
# export TALOS_DB_PASS='amt202100!'
# export TALOS_DB_NAME=talos

PORT="${PORT:-8200}"
echo ""
echo "[Talos LIVE] open Chrome: http://localhost:${PORT}"
echo ""
exec "$PY" -m uvicorn talos_server:app --port "$PORT" --reload
