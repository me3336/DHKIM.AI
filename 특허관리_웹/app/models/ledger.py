"""비용 원장·대리인 모델."""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import JSON, Boolean, CheckConstraint, Date, DateTime, ForeignKey, Integer, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models._common import created_col, updated_col

LEDGERS = ("APP", "REG")  # APP=결제현황(출원…), REG=결제현황(등록…)
LEDGER_LABELS = {"APP": "출원", "REG": "등록"}
# 회계 성격 — 출원 원장은 '투자(특허취득, 자산)', 등록 원장은 '지급수수료(비용)'.
# 두 원장은 계정이 달라 어떤 화면에서도 합산하지 않는다.
LEDGER_ACCOUNT_LABELS = {"APP": "출원 투자(특허취득·자산)", "REG": "등록 지급수수료(특허·비용)"}


class Agent(Base):
    """대리인(특허사무소). direct_phone/mobile/email 은 개인정보 → finance/admin 만."""
    __tablename__ = "agent"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    aliases: Mapped[list | None] = mapped_column(JSON)
    phone: Mapped[str | None] = mapped_column(Text)
    fax: Mapped[str | None] = mapped_column(Text)
    homepage: Mapped[str | None] = mapped_column(Text)
    contact_name: Mapped[str | None] = mapped_column(Text)
    contact_title: Mapped[str | None] = mapped_column(Text)
    contact_dept: Mapped[str | None] = mapped_column(Text)
    direct_phone: Mapped[str | None] = mapped_column(Text)
    mobile: Mapped[str | None] = mapped_column(Text)
    email: Mapped[str | None] = mapped_column(Text)
    address: Mapped[str | None] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)


class LedgerEntry(Base):
    """결제현황 원장 1행. 집계 키는 (ledger, kind, no) — patent_id 는 참고용."""
    __tablename__ = "ledger_entry"
    __table_args__ = (CheckConstraint("ledger IN ('APP','REG')"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ledger: Mapped[str] = mapped_column(Text, nullable=False)
    written_date: Mapped[date | None] = mapped_column(Date)
    no: Mapped[int | None] = mapped_column(Integer)
    kind: Mapped[str | None] = mapped_column(Text)
    agent_text: Mapped[str | None] = mapped_column(Text)
    agent_id: Mapped[int | None] = mapped_column(ForeignKey("agent.id", ondelete="SET NULL"))
    status_at: Mapped[str | None] = mapped_column(Text)
    content: Mapped[str | None] = mapped_column(Text)
    fee: Mapped[int | None] = mapped_column(Integer)
    vat: Mapped[int | None] = mapped_column(Integer)
    official_fee: Mapped[int | None] = mapped_column(Integer)
    remit_fee: Mapped[int | None] = mapped_column(Integer)
    total: Mapped[int | None] = mapped_column(Integer)
    total_only: Mapped[bool] = mapped_column(Boolean(create_constraint=False), nullable=False, default=False, server_default="0")
    paid_date: Mapped[date | None] = mapped_column(Date)
    invoice_date: Mapped[date | None] = mapped_column(Date)
    receipt_date: Mapped[date | None] = mapped_column(Date)
    note: Mapped[str | None] = mapped_column(Text)
    markers: Mapped[str | None] = mapped_column(Text)
    patent_id: Mapped[int | None] = mapped_column(ForeignKey("patent.id", ondelete="SET NULL"))
    source_row: Mapped[int | None] = mapped_column(Integer)
    raw_json: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_at: Mapped[datetime] = created_col()
    updated_at: Mapped[datetime] = updated_col()
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime)

    agent = relationship("Agent", foreign_keys=[agent_id])

    def recompute_total(self) -> None:
        """total = fee + official_fee + remit_fee (total_only 행은 그대로). vat 기본 = round(fee*0.1)."""
        if self.vat is None and self.fee is not None:
            self.vat = round(self.fee * 0.1)
        if not self.total_only:
            self.total = (self.fee or 0) + (self.official_fee or 0) + (self.remit_fee or 0)
