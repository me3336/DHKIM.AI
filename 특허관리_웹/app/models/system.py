"""시스템 모델: 감사로그, 가져오기 배치, 내보내기 로그, 데이터 점검, 설정, 저장필터, 백업로그."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Integer, LargeBinary, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models._common import NOW_SQL, now


def _ts() -> Mapped[datetime]:
    return mapped_column(DateTime, nullable=False, default=now, server_default=NOW_SQL)


class AuditLog(Base):
    """변경 이력. entity_id/batch_id 는 TEXT(복합키·UUID 허용)."""
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = _ts()
    role: Mapped[str | None] = mapped_column(Text)
    actor_name: Mapped[str | None] = mapped_column(Text)
    client_ip: Mapped[str | None] = mapped_column(Text)
    hostname: Mapped[str | None] = mapped_column(Text)
    entity: Mapped[str] = mapped_column(Text, nullable=False)
    entity_id: Mapped[str | None] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    field: Mapped[str | None] = mapped_column(Text)
    old: Mapped[str | None] = mapped_column(Text)
    new: Mapped[str | None] = mapped_column(Text)
    batch_id: Mapped[str | None] = mapped_column(Text)


class ImportBatch(Base):
    """엑셀 가져오기 배치. status: preview → applied → (rolled_back)."""
    __tablename__ = "import_batch"
    __table_args__ = (CheckConstraint("status IN ('preview','applied','rolled_back')"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    filename: Mapped[str | None] = mapped_column(Text)
    sha256: Mapped[str | None] = mapped_column(Text)
    ts: Mapped[datetime] = _ts()
    actor: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="preview", server_default="preview")
    summary_json: Mapped[str | None] = mapped_column(Text)
    pre_backup_path: Mapped[str | None] = mapped_column(Text)


class ExportLog(Base):
    """내보내기 기록 + 3-way diff 기준 스냅샷(gzip JSON)."""
    __tablename__ = "export_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = _ts()
    role: Mapped[str | None] = mapped_column(Text)
    filename: Mapped[str | None] = mapped_column(Text)
    snapshot_gz: Mapped[bytes | None] = mapped_column(LargeBinary)


class DataIssue(Base):
    """데이터 점검 항목. severity: auto_fixed(자동정리) | review(검토필요)."""
    __tablename__ = "data_issue"
    __table_args__ = (CheckConstraint("severity IN ('auto_fixed','review')"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batch.id", ondelete="SET NULL"))
    entity: Mapped[str | None] = mapped_column(Text)
    entity_id: Mapped[int | None] = mapped_column(Integer)
    sheet: Mapped[str | None] = mapped_column(Text)
    row: Mapped[int | None] = mapped_column(Integer)
    col: Mapped[str | None] = mapped_column(Text)
    rule_code: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(Text, nullable=False)
    raw_value: Mapped[str | None] = mapped_column(Text)
    suggested: Mapped[str | None] = mapped_column(Text)
    resolution: Mapped[str | None] = mapped_column(Text)
    resolved_by: Mapped[str | None] = mapped_column(Text)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime)


class Setting(Base):
    """키-값 설정 (passcode_admin, passcode_finance 등)."""
    __tablename__ = "setting"
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[str | None] = mapped_column(Text)


class SavedFilter(Base):
    """특허 목록 저장 필터."""
    __tablename__ = "saved_filter"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    owner_name: Mapped[str | None] = mapped_column(Text)
    is_shared: Mapped[bool] = mapped_column(Boolean(create_constraint=False), nullable=False, default=False, server_default="0")
    query_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}", server_default="{}")


class BackupLog(Base):
    """백업 실행 기록. status: ok | partial(로컬 성공·추가 경로/엑셀 실패) | failed."""
    __tablename__ = "backup_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = _ts()
    reason: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    path: Mapped[str | None] = mapped_column(Text)
    message: Mapped[str | None] = mapped_column(Text)
    size: Mapped[int | None] = mapped_column(Integer)


def get_setting(session, key: str, default: str | None = None) -> str | None:
    """setting 테이블 값 조회."""
    row = session.get(Setting, key)
    return row.value if row is not None and row.value is not None else default


def set_setting(session, key: str, value: str | None) -> None:
    """setting 테이블 값 저장(upsert). 커밋은 호출자가."""
    row = session.get(Setting, key)
    if row is None:
        session.add(Setting(key=key, value=value))
    else:
        row.value = value
