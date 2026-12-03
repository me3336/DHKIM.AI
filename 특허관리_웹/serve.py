r"""운영 서버 실행 (waitress). run.bat 이 호출한다.

    .venv\Scripts\python.exe serve.py
"""
from __future__ import annotations

import logging
import sys

from waitress import serve

from app import create_app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log = logging.getLogger("patent_web")
    app = create_app()

    # 자동 백업 스케줄러 (구현 전이거나 실패해도 서버는 뜬다)
    try:
        from app.services.backup import start_scheduler
        start_scheduler(app)
        log.info("백업 스케줄러 시작: %s", ", ".join(app.config["backup_times"]))
    except NotImplementedError:
        log.warning("백업 스케줄러가 아직 구현되지 않았습니다.")
    except Exception:  # noqa: BLE001
        log.exception("백업 스케줄러 시작 실패 — 서버는 계속 실행합니다.")

    host, port = app.config["host"], app.config["port"]
    log.info("특허관리 웹 시작: http://%s:%s  (종료: Ctrl+C)", "localhost" if host == "0.0.0.0" else host, port)
    serve(app, host=host, port=port, threads=8, ident="patent_web")


if __name__ == "__main__":
    sys.exit(main())
