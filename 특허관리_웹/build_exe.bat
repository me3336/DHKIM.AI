@echo off
chcp 65001 >nul
rem 특허관리.exe 빌드 — 결과물은 이 폴더의 특허관리.exe
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
    echo [오류] .venv 가 없습니다. install.bat 을 먼저 실행하세요.
    pause
    exit /b 1
)
.venv\Scripts\python.exe -m pip install --quiet "pyinstaller==6.*"
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --distpath . --workpath build\pyinstaller 특허관리.spec
if errorlevel 1 (
    echo [오류] 빌드 실패
    pause
    exit /b 1
)
echo.
echo 빌드 완료: %~dp0특허관리.exe
pause
