"""모델 공통 헬퍼 (컬럼 기본값 등)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, text
from sqlalchemy.orm import Mapped, mapped_column

# SQL 쪽 DEFAULT 와 동일한 로컬시각
NOW_SQL = text("(datetime('now','localtime'))")


def now() -> datetime:
    """로컬 현재시각 (초 단위)."""
    return datetime.now().replace(microsecond=0)


def created_col() -> Mapped[datetime]:
    return mapped_column(DateTime, nullable=False, default=now, server_default=NOW_SQL)


def updated_col() -> Mapped[datetime]:
    return mapped_column(DateTime, nullable=False, default=now, onupdate=now, server_default=NOW_SQL)
