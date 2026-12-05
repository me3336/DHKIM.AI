@echo off
chcp 65001 >nul
setlocal
REM 특허관리 웹 — 작업 스케줄러(schtasks) 예약 백업 (서버 내장 스케줄러를 못 쓸 때의 대안)
REM   등록:   scripts\backup_task.bat install        (기본 12:30, 18:30)
REM   제거:   scripts\backup_task.bat uninstall
REM   실행:   scripts\backup_task.bat                (즉시 1회 백업 — 작업 스케줄러가 호출)
cd /d "%~dp0.."
set "APPDIR=%CD%"
set "PY=%APPDIR%\.venv\Scripts\python.exe"
set "TASK=PatentWebBackup"

if /i "%~1"=="install" goto :install
if /i "%~1"=="uninstall" goto :uninstall

if not exist "%APPDIR%\data" mkdir "%APPDIR%\data"
"%PY%" manage.py backup >> "%APPDIR%\data\backup_task.log" 2>&1
exit /b %ERRORLEVEL%

:install
schtasks /Create /F /TN "%TASK%_1230" /SC DAILY /ST 12:30 /TR "\"%~f0\"" /RL HIGHEST
schtasks /Create /F /TN "%TASK%_1830" /SC DAILY /ST 18:30 /TR "\"%~f0\"" /RL HIGHEST
echo 예약 완료: 매일 12:30, 18:30 (로그: data\backup_task.log)
echo 서버(serve.py)를 함께 실행 중이면 서버 내장 스케줄러와 중복되니 둘 중 하나만 쓰세요.
pause
exit /b 0

:uninstall
schtasks /Delete /F /TN "%TASK%_1230"
schtasks /Delete /F /TN "%TASK%_1830"
echo 예약을 제거했습니다.
pause
exit /b 0
