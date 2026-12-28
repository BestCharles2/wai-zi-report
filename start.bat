@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv" (
    echo 建立 Python 虛擬環境 (.venv)...
    python -m venv .venv
)

call .venv\Scripts\activate.bat
echo 安裝／確認相依套件...
pip install -q -r requirements.txt

echo 啟動外資盤前／盤後報告：http://127.0.0.1:8787
echo （關閉視窗或按 Ctrl+C 停止服務）
python -m uvicorn server:app --host 127.0.0.1 --port 8787
pause
