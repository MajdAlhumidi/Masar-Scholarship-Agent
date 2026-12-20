@echo off
cd /d "%~dp0"
if exist .venv\Scripts\python.exe (
  .venv\Scripts\python.exe telegram_bot.py
) else (
  python telegram_bot.py
)
pause
