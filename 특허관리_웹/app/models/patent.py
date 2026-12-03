"""특허 마스터·첨부·기한확인 모델."""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, Integer, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models._common import NOW_SQL, created_col, now, updated_col

# 상태를 이 값들로 바꾸면 abandon_date 가 비었을 때 오늘로 채운다 (DESIGN §3)
CLOSED_STATUSES = ("포기", "소멸", "취소", "말소")
KINDS = ("특허", "실용신안", "디자인", "상표")
STATUSES = ("출원", "공개", "등록", "거절", "포기", "취소", "이전", "소멸", "말소")


class Patent(Base):
    """특허현황(마스터) 1행. 자연키 (kind, no, dup_seq)."""
    __tablename__ = "patent"
    __table_args__ = (UniqueConstraint("kind", "no", "dup_seq"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    no: Mapped[int] = mapped_column(Integer, nullable=False)
    dup_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    mgmt_no: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str | None] = mapped_column(Text)
    filed_date: Mapped[date | None] = mapped_column(Date)
    app_no: Mapped[str | None] = mapped_column(Text)
    reg_date: Mapped[date | None] = mapped_column(Date)
    reg_date_raw: Mapped[str | None] = mapped_column(Text)
    reg_no: Mapped[str | None] = mapped_column(Text)
    applicants: Mapped[str | None] = mapped_column(Text)
    agent_id: Mapped[int | None] = mapped_column(ForeignKey("agent.id", ondelete="SET NULL"))
    agent_name: Mapped[str | None] = mapped_column(Text)
    country: Mapped[str | None] = mapped_column(Text)
    inventors_raw: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    family_parent_id: Mapped[int | None] = mapped_column(ForeignKey("patent.id", ondelete="SET NULL"))
    family_raw: Mapped[str | None] = mapped_column(Text)
    equipment: Mapped[str | None] = mapped_column(Text)
    remark: Mapped[str | None] = mapped_column(Text)
    business_unit: Mapped[str | None] = mapped_column(Text)
    reg_cost_override: Mapped[int | None] = mapped_column(Integer)
    override_note: Mapped[str | None] = mapped_column(Text)
    abandon_date: Mapped[date | None] = mapped_column(Date)
    sheet_order: Mapped[int | None] = mapped_column(Integer)
    source_row: Mapped[int | None] = mapped_column(Integer)
    raw_json: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_at: Mapped[datetime] = created_col()
    updated_at: Mapped[datetime] = updated_col()
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime)

    agent = relationship("Agent", lazy="joined", foreign_keys=[agent_id])
    family_parent = relationship("Patent", remote_side=[id], foreign_keys=[family_parent_id])
    inventors = relationship(
        "PatentInventor", back_populates="patent", cascade="all, delete-orphan",
        order_by="PatentInventor.ord",
    )
    rewards = relationship("Reward", back_populates="patent", cascade="all, delete-orphan")
    attachments = relationship("Attachment", back_populates="patent", cascade="all, delete-orphan")

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    @property
    def label(self) -> str:
        """화면 표시용 키 (예: '특허 #12', 중복이면 '특허 #400-1')."""
        suffix = f"-{self.dup_seq}" if self.dup_seq else ""
        return f"{self.kind} #{self.no}{suffix}"

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Patent {self.id} {self.label} {self.status}>"


class Attachment(Base):
    """첨부파일 (data/attachments 하위 저장)."""
    __tablename__ = "attachment"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    patent_id: Mapped[int] = mapped_column(ForeignKey("patent.id", ondelete="CASCADE"), nullable=False)
    category: Mapped[str] = mapped_column(Text, nullable=False, default="기타", server_default="기타")
    orig_name: Mapped[str] = mapped_column(Text, nullable=False)
    stored_path: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str | None] = mapped_column(Text)
    size: Mapped[int | None] = mapped_column(Integer)
    mime: Mapped[str | None] = mapped_column(Text)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now, server_default=NOW_SQL)
    uploader: Mapped[str | None] = mapped_column(Text)

    patent = relationship("Patent", back_populates="attachments")


class DeadlineAck(Base):
    """기한 확인 기록. state='납부완료'인 회차는 다음 회차로 넘긴다."""
    __tablename__ = "deadline_ack"
    __table_args__ = (CheckConstraint("state IN ('납부완료','포기예정','검토중')"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    patent_id: Mapped[int] = mapped_column(ForeignKey("patent.id", ondelete="CASCADE"), nullable=False)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    ts: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now, server_default=NOW_SQL)
    actor: Mapped[str | None] = mapped_column(Text)
