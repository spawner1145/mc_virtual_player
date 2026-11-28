@echo off
cd /d "%~dp0"
echo [MCVP] Starting MC Virtual Player Control UI & Python MCP Gateway on http://127.0.0.1:3800
python backend/app.py
pause
