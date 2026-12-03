@echo off
chcp 65001 >nul
REM 특허관리 웹 — 최초 설치 (Python 3.12 필요)
cd /d "%~dp0"
if not exist .venv (
    echo [1/2] 가상환경 생성 중...
    py -3.12 -m venv .venv
    if errorlevel 1 (
        echo Python 3.12 를 찾을 수 없습니다. python.org 에서 설치 후 다시 실행하세요.
        pause
        exit /b 1
    )
)
echo [2/2] 패키지 설치 중...
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
if errorlevel 1 (
    echo 패키지 설치 실패
    pause
    exit /b 1
)
python manage.py init-db
echo.
echo 설치 완료. 관리자 암호 설정: .venv\Scripts\python.exe manage.py set-passcode admin
echo 실행: run.bat
pause
