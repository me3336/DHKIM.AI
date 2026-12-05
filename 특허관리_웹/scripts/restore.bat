@echo off
chcp 65001 >nul
setlocal
REM 특허관리 웹 — 백업 DB 로 복원
REM   사용법: scripts\restore.bat data\backups\20261203_123000\patent_20261203_123000.db
REM   - NSSM 서비스(PatentWeb)가 있으면 멈췄다가 복원 후 다시 시작합니다.
REM   - 복원 직전 DB 는 data\backups\pre_restore_날짜.db 로 자동 보관됩니다.
cd /d "%~dp0.."

if "%~1"=="" (
    echo 사용법: scripts\restore.bat ^<백업 .db 파일 경로^>
    echo.
    echo 최근 로컬 백업:
    dir /b /o-n data\backups 2>nul
    pause
    exit /b 1
)
if not exist "%~1" (
    echo 파일이 없습니다: %~1
    pause
    exit /b 1
)

set "SERVICE=PatentWeb"
set "HAS_SERVICE="
where nssm >nul 2>nul && (
    nssm status %SERVICE% >nul 2>nul && set "HAS_SERVICE=1"
)

echo 현재 DB 를 "%~1" 내용으로 교체합니다.
set /p ANS=계속할까요? (y/N)
if /i not "%ANS%"=="y" (
    echo 취소했습니다.
    exit /b 1
)

if defined HAS_SERVICE (
    echo [1/3] 서비스 중지: %SERVICE%
    nssm stop %SERVICE%
) else (
    echo [1/3] NSSM 서비스가 없습니다. 서버 창(run.bat)이 열려 있으면 먼저 닫아 주세요.
    pause
)

echo [2/3] 복원 실행
".venv\Scripts\python.exe" manage.py restore "%~1" --yes
set "RC=%ERRORLEVEL%"

if defined HAS_SERVICE (
    echo [3/3] 서비스 시작: %SERVICE%
    nssm start %SERVICE%
) else (
    echo [3/3] run.bat 으로 서버를 다시 실행하세요.
)

if not "%RC%"=="0" (
    echo 복원 실패 — 위 메시지를 확인하세요. 현재 DB 는 바뀌지 않았거나 원래대로 되돌렸습니다.
) else (
    echo 복원 완료.
)
pause
exit /b %RC%
