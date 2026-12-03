r"""운영 서버 실행 (waitress). run.bat 과 특허관리.exe 의 진입점.

    .venv\Scripts\python.exe serve.py          # 서버 실행
    특허관리.exe                                # 서버 실행 + 브라우저 자동 열기
    특허관리.exe set-passcode admin             # 관리 명령 (manage.py 와 동일)
"""
from __future__ import annotations

import logging
import sys
import threading
import webbrowser

MANAGE_COMMANDS = {"init-db", "set-passcode", "import", "export", "backup", "restore"}


def _safe_console() -> None:
    """한글 Windows 콘솔(cp949)이 표시 못 하는 문자(— 등) 때문에 죽지 않도록 대체 출력."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


def main() -> int:
    _safe_console()
    # exe 에 관리 명령을 붙여 실행하면 manage.py 로 넘긴다
    if len(sys.argv) > 1 and sys.argv[1] in MANAGE_COMMANDS:
        import manage
        return manage.main(sys.argv[1:]) or 0

    from waitress import serve

    from app import create_app
    from app.config import FROZEN

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log = logging.getLogger("patent_web")
    app = create_app()

    # 자동 백업 스케줄러 (실패해도 서버는 뜬다)
    try:
        from app.services.backup import start_scheduler
        start_scheduler(app)
        log.info("백업 스케줄러 시작: %s", ", ".join(app.config["backup_times"]))
    except NotImplementedError:
        log.warning("백업 스케줄러가 아직 구현되지 않았습니다.")
    except Exception:  # noqa: BLE001
        log.exception("백업 스케줄러 시작 실패 — 서버는 계속 실행합니다.")

    host, port = app.config["host"], app.config["port"]
    url = f"http://localhost:{port}"
    log.info("특허관리 웹 시작: %s  (종료: 이 창을 닫거나 Ctrl+C)", url if host == "0.0.0.0" else f"http://{host}:{port}")
    log.info("데이터 폴더: %s", app.config["DATA_DIR"])

    # exe 로 실행하면 브라우저를 자동으로 연다
    if FROZEN and "--no-browser" not in sys.argv:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()

    serve(app, host=host, port=port, threads=8, ident="patent_web")
    return 0


if __name__ == "__main__":
    sys.exit(main())
