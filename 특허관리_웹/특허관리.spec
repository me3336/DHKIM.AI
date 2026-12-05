# -*- mode: python ; coding: utf-8 -*-
# PyInstaller 빌드 설정 — build_exe.bat 으로 실행한다.
# 결과: 프로젝트 폴더에 특허관리.exe (단일 파일). data\, instance\ 는 exe 옆 폴더를 사용한다.
from PyInstaller.utils.hooks import collect_submodules, copy_metadata

datas = [
    ("app/templates", "app/templates"),
    ("app/static", "app/static"),
    ("migrations", "migrations"),
]
datas += copy_metadata("APScheduler")  # 'date'·'cron' 트리거를 entry point 로 찾기 때문

hiddenimports = (
    collect_submodules("app")
    + collect_submodules("apscheduler")
    + ["manage", "waitress", "tzlocal", "openpyxl"]
)

a = Analysis(
    ["serve.py"],
    pathex=["."],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["pytest", "tkinter", "PyInstaller"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="특허관리",
    console=True,  # 서버 로그 창 — 이 창을 닫으면 서버가 종료된다
    upx=False,
    icon=None,
)
