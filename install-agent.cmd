@echo off
cd /d "%~dp0"
python -m venv .venv
if errorlevel 1 exit /b 1
.venv\Scripts\python.exe -m pip install -r requirements-agent.txt
if errorlevel 1 exit /b 1
if not exist .env copy .env.example .env
echo Edit .env privately, then run start.cmd.
pause
