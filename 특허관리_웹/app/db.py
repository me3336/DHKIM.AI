"""DB 엔진·세션·마이그레이션.

- 웹 요청: ``get_session()`` — 요청마다 1개, teardown 에서 자동 close(예외 시 rollback).
  커밋은 각 뷰가 명시적으로 ``s.commit()`` 한다.
- 스크립트/스케줄러: ``with session_scope(app) as s:`` — 정상 종료 시 commit, 예외 시 rollback.
- 마이그레이션: ``migrations/NNN_*.sql`` 을 ``schema_version`` 과 비교해 미적용분만 순서대로 적용.
"""
from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from flask import Flask, current_app, g, has_app_context
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    """모든 모델의 선언 기반 클래스. 스키마의 원본은 migrations/*.sql 이다."""


_MIGRATION_RE = re.compile(r"^(\d{3})_.+\.sql$")


def make_engine(db_path: str | Path) -> Engine:
    """SQLite 엔진 생성 (WAL, foreign_keys ON, busy_timeout)."""
    engine = create_engine(
        f"sqlite:///{Path(db_path).as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 30},
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _set_pragmas(dbapi_conn, _record):  # noqa: ANN001
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.close()

    return engine


def init_db(app: Flask) -> None:
    """앱에 엔진/세션팩토리를 붙이고 마이그레이션을 실행한다."""
    engine = make_engine(app.config["DB_PATH"])
    factory = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    app.extensions["db_engine"] = engine
    app.extensions["db_session_factory"] = factory
    app.extensions["migrations_applied"] = run_migrations(engine, app.config["migrations_dir"])

    @app.teardown_appcontext
    def _close_session(exc: BaseException | None) -> None:
        s: Session | None = g.pop("db_session", None)
        if s is not None:
            if exc is not None:
                s.rollback()
            s.close()


def get_engine(app: Flask | None = None) -> Engine:
    return (app or current_app).extensions["db_engine"]


def get_session() -> Session:
    """현재 요청(앱 컨텍스트)에 묶인 세션. 요청 종료 시 자동 close."""
    if "db_session" not in g:
        g.db_session = current_app.extensions["db_session_factory"]()
    return g.db_session


@contextmanager
def session_scope(app: Flask | None = None) -> Iterator[Session]:
    """스크립트·스케줄러용 트랜잭션 범위. 정상 종료 시 commit, 예외 시 rollback.

    app 을 생략하면 현재 앱 컨텍스트(current_app)를 사용한다.
    """
    if app is None:
        if not has_app_context():
            raise RuntimeError("session_scope(): app 인자 또는 앱 컨텍스트가 필요합니다.")
        app = current_app._get_current_object()  # type: ignore[attr-defined]
    s: Session = app.extensions["db_session_factory"]()
    try:
        yield s
        s.commit()
    except BaseException:
        s.rollback()
        raise
    finally:
        s.close()


# ---------------------------------------------------------------------------
# 마이그레이션
# ---------------------------------------------------------------------------
def list_migrations(migrations_dir: str | Path) -> list[tuple[int, str, Path]]:
    """(버전, 파일명, 경로) 목록을 버전순으로."""
    out = []
    for p in sorted(Path(migrations_dir).glob("*.sql")):
        m = _MIGRATION_RE.match(p.name)
        if m:
            out.append((int(m.group(1)), p.name, p))
    versions = [v for v, _, _ in out]
    if len(versions) != len(set(versions)):
        raise RuntimeError(f"마이그레이션 번호 중복: {versions}")
    return out


def run_migrations(engine: Engine, migrations_dir: str | Path) -> list[str]:
    """미적용 마이그레이션을 적용하고 적용한 파일명 목록을 돌려준다 (멱등).

    각 파일은 단일 트랜잭션으로 실행된다. SQL 파일 안에 PRAGMA journal_mode 등
    트랜잭션 밖에서만 가능한 문장은 넣지 말 것.
    """
    applied: list[str] = []
    raw = engine.raw_connection()
    try:
        conn: sqlite3.Connection = raw.driver_connection  # type: ignore[assignment]
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_version ("
            " version INTEGER PRIMARY KEY,"
            " name TEXT NOT NULL,"
            " applied_at TEXT NOT NULL DEFAULT (datetime('now','localtime')))"
        )
        conn.commit()
        done = {row[0] for row in conn.execute("SELECT version FROM schema_version")}
        for version, name, path in list_migrations(migrations_dir):
            if version in done:
                continue
            sql = path.read_text(encoding="utf-8")
            safe_name = name.replace("'", "''")
            script = (
                "BEGIN;\n"
                f"{sql}\n;\n"
                f"INSERT INTO schema_version(version, name) VALUES ({version}, '{safe_name}');\n"
                "COMMIT;\n"
            )
            try:
                conn.executescript(script)
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            applied.append(name)
    finally:
        raw.close()
    return applied


def current_schema_version(engine: Engine) -> int:
    with engine.connect() as c:
        v = c.exec_driver_sql("SELECT MAX(version) FROM schema_version").scalar()
    return int(v or 0)
