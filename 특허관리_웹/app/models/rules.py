"""코드표·기준 규칙 모델: code_status, code_business_unit, country, term_rule, annuity_rule, reconcile_book."""
from __future__ import annotations

import json

from sqlalchemy import Boolean, CheckConstraint, Integer, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class CodeStatus(Base):
    """상태 코드 + 칩 색상."""
    __tablename__ = "code_status"
    name: Mapped[str] = mapped_column(Text, primary_key=True)
    color: Mapped[str] = mapped_column(Text, nullable=False)
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class CodeBusinessUnit(Base):
    """사업부 코드."""
    __tablename__ = "code_business_unit"
    name: Mapped[str] = mapped_column(Text, primary_key=True)
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class Country(Base):
    """국가 (code = 한글 국가명)."""
    __tablename__ = "country"
    code: Mapped[str] = mapped_column(Text, primary_key=True)
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class TermRule(Base):
    """존속기간 규칙: 특허·디자인 출원+20y, 실용신안 출원+10y, 상표 등록+10y 갱신."""
    __tablename__ = "term_rule"
    __table_args__ = (CheckConstraint("base IN ('REG','FILE')"),)
    kind: Mapped[str] = mapped_column(Text, primary_key=True)
    base: Mapped[str] = mapped_column(Text, nullable=False)
    years: Mapped[int] = mapped_column(Integer, nullable=False)


class AnnuityRule(Base):
    """연차료 규칙. country NULL = 모든 국가, kind NULL = 모든 구분.

    조회 우선순위: (country, kind) > (NULL, kind) > (country, NULL).
    """
    __tablename__ = "annuity_rule"
    __table_args__ = (
        CheckConstraint("base IN ('REG','FILE')"),
        CheckConstraint("rule IN ('YEARLY','US_MAINT','TM_RENEW','NONE')"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    country: Mapped[str | None] = mapped_column(Text)
    kind: Mapped[str | None] = mapped_column(Text)
    base: Mapped[str] = mapped_column(Text, nullable=False)
    rule: Mapped[str] = mapped_column(Text, nullable=False)
    start_year: Mapped[int | None] = mapped_column(Integer)
    months_json: Mapped[str | None] = mapped_column(Text)
    accuracy_note: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean(create_constraint=False), nullable=False, default=True)

    @property
    def months(self) -> list[int]:
        """months_json 을 정수 리스트로."""
        return list(json.loads(self.months_json)) if self.months_json else []


class ReconcileBook(Base):
    """대사 — 장부(수기) 금액. scope: '등록' | '출원중'."""
    __tablename__ = "reconcile_book"
    __table_args__ = (CheckConstraint("scope IN ('등록','출원중')"),)
    kind: Mapped[str] = mapped_column(Text, primary_key=True)
    scope: Mapped[str] = mapped_column(Text, primary_key=True)
    book_amount: Mapped[int | None] = mapped_column(Integer)
