@echo off
chcp 65001 >nul
REM 특허관리 웹 — 서버 실행
cd /d "%~dp0"
call .venv\Scripts\activate.bat
python serve.py
pause
