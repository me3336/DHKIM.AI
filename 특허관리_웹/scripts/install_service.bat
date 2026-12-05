@echo off
chcp 65001 >nul
setlocal
REM 특허관리 웹 — Windows 서비스 등록 (NSSM) + 방화벽 규칙
REM   관리자 권한 명령 프롬프트에서 실행하세요.
REM   NSSM: https://nssm.cc 에서 받은 nssm.exe 를 PATH 또는 이 scripts 폴더에 두세요.
cd /d "%~dp0.."
set "APPDIR=%CD%"
set "SERVICE=PatentWeb"
set "PORT=8573"
set "PY=%APPDIR%\.venv\Scripts\python.exe"

net session >nul 2>nul
if errorlevel 1 (
    echo 관리자 권한이 필요합니다. "관리자 권한으로 실행" 한 명령 프롬프트에서 다시 실행하세요.
    pause
    exit /b 1
)
if not exist "%PY%" (
    echo 가상환경이 없습니다. 먼저 install.bat 을 실행하세요.
    pause
    exit /b 1
)

set "NSSM=nssm"
if exist "%~dp0nssm.exe" set "NSSM=%~dp0nssm.exe"
"%NSSM%" version >nul 2>nul
if errorlevel 1 (
    where nssm >nul 2>nul
    if errorlevel 1 goto :no_nssm
)

echo [1/3] 서비스 등록: %SERVICE%
"%NSSM%" install %SERVICE% "%PY%" serve.py
"%NSSM%" set %SERVICE% AppDirectory "%APPDIR%"
"%NSSM%" set %SERVICE% DisplayName "특허관리 웹"
"%NSSM%" set %SERVICE% Description "특허관리 웹 서버 (waitress, 포트 %PORT%)"
"%NSSM%" set %SERVICE% Start SERVICE_AUTO_START
"%NSSM%" set %SERVICE% AppStdout "%APPDIR%\data\service.log"
"%NSSM%" set %SERVICE% AppStderr "%APPDIR%\data\service.log"
"%NSSM%" set %SERVICE% AppRotateFiles 1
"%NSSM%" set %SERVICE% AppRotateBytes 10485760
"%NSSM%" set %SERVICE% AppExit Default Restart

echo [2/3] 방화벽 규칙: TCP %PORT% (도메인/개인 네트워크만)
netsh advfirewall firewall delete rule name="PatentWeb %PORT%" >nul 2>nul
netsh advfirewall firewall add rule name="PatentWeb %PORT%" dir=in action=allow protocol=TCP localport=%PORT% profile=domain,private

echo [3/3] 서비스 시작
"%NSSM%" start %SERVICE%
echo.
echo 완료. 다른 PC 에서 http://^<이 PC 의 IP^>:%PORT% 로 접속하세요 (관리자 설정 ^> 시스템 정보에 주소 표시).
echo 서비스 관리: nssm stop/start/restart %SERVICE% , 제거: nssm remove %SERVICE% confirm
pause
exit /b 0

:no_nssm
echo NSSM(nssm.exe)을 찾을 수 없습니다. 수동 설치 방법:
echo   1. https://nssm.cc/download 에서 nssm 을 받아 win64\nssm.exe 를 %~dp0 에 복사
echo   2. 이 스크립트를 다시 실행
echo.
echo   또는 직접 등록:
echo     nssm install %SERVICE% "%PY%" serve.py
echo     nssm set %SERVICE% AppDirectory "%APPDIR%"
echo     nssm set %SERVICE% Start SERVICE_AUTO_START
echo     netsh advfirewall firewall add rule name="PatentWeb %PORT%" dir=in action=allow protocol=TCP localport=%PORT% profile=domain,private
echo.
echo   서비스 없이 쓰려면 run.bat 을 실행하고 창을 열어 두세요 (자동 백업은 scripts\backup_task.bat 로 예약 가능).
pause
exit /b 1
