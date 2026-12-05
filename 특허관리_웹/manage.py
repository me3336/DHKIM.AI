r"""관리 명령 (CLI).

    .venv\Scripts\python.exe manage.py init-db
    .venv\Scripts\python.exe manage.py set-passcode admin            (대화형 입력)
    .venv\Scripts\python.exe manage.py set-passcode finance --value 1234
    .venv\Scripts\python.exe manage.py import "D:\...\최신지식재산권현황.xlsm"
    .venv\Scripts\python.exe manage.py export data\exports\현황.xlsx
    .venv\Scripts\python.exe manage.py backup
    .venv\Scripts\python.exe manage.py restore data\backups\patent_20260101_1230.db
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import sys
from pathlib import Path

from app import create_app
from app.db import current_schema_version, get_engine, session_scope


def cmd_init_db(app, args) -> int:
    applied = app.extensions.get("migrations_applied", [])
    print(f"DB: {app.config['DB_PATH']}")
    print(f"적용한 마이그레이션: {', '.join(applied) if applied else '(없음 — 최신 상태)'}")
    print(f"스키마 버전: {current_schema_version(get_engine(app))}")
    return 0


def cmd_set_passcode(app, args) -> int:
    from app.auth.roles import ROLE_LABELS, set_passcode
    from app.services import audit

    value = args.value
    if value is None:
        value = getpass.getpass(f"{ROLE_LABELS[args.role]} 암호: ")
        again = getpass.getpass("한 번 더: ")
        if value != again:
            print("두 입력이 다릅니다.", file=sys.stderr)
            return 1
    try:
        with session_scope(app) as s:
            set_passcode(s, args.role, value)
            audit.log(s, "setting", f"passcode_{args.role}", "set_passcode")
    except ValueError as e:
        print(f"오류: {e}", file=sys.stderr)
        return 1
    print(f"{ROLE_LABELS[args.role]} 암호를 설정했습니다.")
    return 0


def cmd_import(app, args) -> int:
    from app.excel.importer import apply_initial, parse_workbook
    from app.models import ImportBatch

    path = Path(args.path)
    if not path.exists():
        print(f"파일이 없습니다: {path}", file=sys.stderr)
        return 1
    staging = parse_workbook(path)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    with session_scope(app) as s:
        batch = ImportBatch(filename=path.name, sha256=sha, actor="manage.py", status="preview")
        s.add(batch)
        s.flush()
        counts = apply_initial(s, staging, batch.id)
        batch.status = "applied"
        batch.summary_json = json.dumps(counts, ensure_ascii=False)
    print(f"가져오기 완료: {counts}")
    return 0


def cmd_export(app, args) -> int:
    from app.excel.exporter import export_full

    with session_scope(app) as s:
        result = export_full(s, args.path, "admin")
    print(f"내보내기 완료: {result}")
    return 0


def cmd_backup(app, args) -> int:
    from app.services.backup import run_backup

    with app.app_context():
        result = run_backup("manual", app)
    print(json.dumps({k: v for k, v in result.items() if k != "manifest"}, ensure_ascii=False, default=str, indent=2))
    return 0 if result.get("status") in ("ok", "partial") else 1


def cmd_restore(app, args) -> int:
    from app.services.backup import restore_backup

    if not args.yes:
        ans = input(f"현재 DB 를 '{args.db}' 로 교체합니다. 계속할까요? (y/N) ")
        if ans.strip().lower() != "y":
            print("취소했습니다.")
            return 1
    with app.app_context():
        result = restore_backup(args.db, app)
    print(json.dumps(result, ensure_ascii=False, default=str, indent=2))
    return 0 if result.get("status") == "ok" else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="manage.py", description="특허관리 웹 관리 명령")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init-db", help="DB 생성·마이그레이션 적용").set_defaults(func=cmd_init_db)

    sp = sub.add_parser("set-passcode", help="재경/관리자 암호 설정")
    sp.add_argument("role", choices=["admin", "finance"])
    sp.add_argument("--value", help="스크립트용 (생략 시 대화형 입력)")
    sp.set_defaults(func=cmd_set_passcode)

    sp = sub.add_parser("import", help="원본 엑셀 최초 가져오기")
    sp.add_argument("path")
    sp.set_defaults(func=cmd_import)

    sp = sub.add_parser("export", help="전체 엑셀 내보내기")
    sp.add_argument("path")
    sp.set_defaults(func=cmd_export)

    sub.add_parser("backup", help="즉시 백업").set_defaults(func=cmd_backup)

    sp = sub.add_parser("restore", help="백업 DB 로 복원")
    sp.add_argument("db")
    sp.add_argument("-y", "--yes", action="store_true", help="확인 없이 진행")
    sp.set_defaults(func=cmd_restore)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    app = create_app()
    try:
        return args.func(app, args)
    except NotImplementedError as e:
        print(f"아직 구현되지 않은 기능입니다: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
