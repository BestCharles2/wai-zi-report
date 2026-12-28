#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  echo "建立 Python 虛擬環境 (.venv)..."
  python3 -m venv .venv
fi

# shellcheck disable=SC1091
source .venv/bin/activate
echo "安裝／確認相依套件..."
pip install -q -r requirements.txt

echo "啟動外資盤前／盤後報告：http://127.0.0.1:8787"
echo "（按 Ctrl+C 停止服務）"
exec python3 -m uvicorn server:app --host 127.0.0.1 --port 8787
