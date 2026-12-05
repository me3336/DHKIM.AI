"""사람·발명자·포상 모델."""
from __future__ import annotations

from datetime import date

from sqlalchemy import Boolean, CheckConstraint, Date, Float, ForeignKey, Integer, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

REWARD_TYPES = ("APP", "REG")
REWARD_STATUSES = ("무", "지급", "미정", "거절")
REWARD_UNIT = 10_000  # 엑셀 포상 숫자 × 10,000원


class Person(Base):
    """발명자(사람). 동명이인 가능 → name UNIQUE 아님."""
    __tablename__ = "person"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    dept: Mapped[str | None] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean(create_constraint=False), nullable=False, default=True, server_default="1")

    inventorships = relationship("PatentInventor", back_populates="person")


class PatentInventor(Base):
    """특허-발명자 연결. role: REAL(실발명자, '(실)' 접미) | NOMINAL."""
    __tablename__ = "patent_inventor"
    __table_args__ = (CheckConstraint("role IN ('REAL','NOMINAL')"),)
    patent_id: Mapped[int] = mapped_column(ForeignKey("patent.id", ondelete="CASCADE"), primary_key=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    share_pct: Mapped[float | None] = mapped_column(Float)
    ord: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    raw_token: Mapped[str | None] = mapped_column(Text)

    patent = relationship("Patent", back_populates="inventors")
    person = relationship("Person", back_populates="inventorships", lazy="joined")


class Reward(Base):
    """출원(APP)/등록(REG) 포상. person_id NULL = 발명자 전체. amount 는 원 단위."""
    __tablename__ = "reward"
    __table_args__ = (
        CheckConstraint("type IN ('APP','REG')"),
        CheckConstraint("status IN ('무','지급','미정','거절')"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    patent_id: Mapped[int] = mapped_column(ForeignKey("patent.id", ondelete="CASCADE"), nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    person_id: Mapped[int | None] = mapped_column(ForeignKey("person.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(Text, nullable=False)
    amount: Mapped[int | None] = mapped_column(Integer)
    paid_date: Mapped[date | None] = mapped_column(Date)
    paid_raw: Mapped[str | None] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)

    patent = relationship("Patent", back_populates="rewards")
    person = relationship("Person")
