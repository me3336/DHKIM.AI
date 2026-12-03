"""WP8 — '납부 확인 필요'(unpaid_suspects) 탐지 테스트."""
from __future__ import annotations

from datetime import date, datetime

import pytest

from app.models import DeadlineAck, LedgerEntry, Patent
from app.services import payments

TODAY = date(2026, 8, 1)
DUE = date(2026, 6, 1)          # 한국 등록 2020-06-01 → 2026-06-01 7년차 (61일 지남)


def KR(no: int, reg=date(2020, 6, 1), status="등록", country="한국", kind="특허", **kw) -> Patent:
    return Patent(kind=kind, no=no, status=status, country=country, filed_date=date(2019, 1, 1),
                  reg_date=reg, title=f"T{no}", **kw)


def REG(no, content="7년차 연차료", written=None, paid=None, agent=None, kind="특허", deleted=False):
    return LedgerEntry(ledger="REG", kind=kind, no=no, total=100000, status_at="등록", content=content,
                       written_date=written, paid_date=paid, agent_text=agent,
                       deleted_at=datetime(2026, 7, 1) if deleted else None)


def _ids(rows):
    return {r["no"] for r in rows}


def test_no_ledger_is_suspect(db):
    db.add(KR(1))
    db.commit()
    rows = payments.unpaid_suspects(db, TODAY)
    assert len(rows) == 1
    r = rows[0]
    assert r["due_date"] == DUE and r["year_no"] == 7 and r["days_since"] == 61
    assert r["ack_state"] is None and r["patent"].no == 1


def test_matching_ledger_clears(db):
    db.add_all([
        KR(1), REG(1, written=date(2026, 5, 20)),                                   # 연차료 내용 → 납부
        KR(2), REG(2, content="기타 비용", paid=date(2026, 6, 10), agent="마크프로"),  # 대행 업체 → 납부
        KR(3), REG(3, content="수수료", written=date(2026, 6, 2), agent="지로"),       # 특허청 직납 → 납부
        KR(4), REG(4, content="유지료", written=date(2025, 6, 1)),                   # 납기-180일 이전 → 근거 아님
        KR(5), REG(5, content="의견서 대응", written=date(2026, 6, 1)),               # 연차료 아님
        KR(6), REG(6, written=date(2026, 6, 1), deleted=True),                      # 삭제 행 무시
        KR(7), REG(7, written=date(2026, 6, 1), kind="상표"),                       # 다른 구분
    ])
    db.commit()
    assert _ids(payments.unpaid_suspects(db, TODAY)) == {4, 5, 6, 7}


def test_ack_paid_clears_but_other_ack_keeps(db):
    p1, p2 = KR(1), KR(2)
    db.add_all([p1, p2])
    db.flush()
    db.add_all([DeadlineAck(patent_id=p1.id, due_date=DUE, state="납부완료"),
                DeadlineAck(patent_id=p2.id, due_date=DUE, state="검토중")])
    db.commit()
    rows = payments.unpaid_suspects(db, TODAY)
    assert _ids(rows) == {2}
    assert rows[0]["ack_state"] == "검토중"


def test_lookback_and_scope(db):
    db.add_all([
        KR(1, reg=date(2020, 1, 10)),             # 마지막 회차 2026-01-10 → 203일 전 → 범위 밖
        KR(2, status="포기"),                      # 등록 아님
        KR(3, country="PCT"),                      # 규칙 NONE
        KR(4, reg=date(2025, 6, 1)),               # 4년차(2028)부터 → 지난 회차 없음
        KR(5, reg=date(2020, 8, 1)),               # 납기 = 오늘 → 아직 지난 회차 아님(2025-08-01 은 범위 밖)
        KR(6, deleted_at=datetime(2026, 1, 1)),    # 삭제
        KR(7, reg=date(2020, 3, 1)),               # 2026-03-01 → 153일 전 → 후보
    ])
    db.commit()
    rows = payments.unpaid_suspects(db, TODAY)
    assert _ids(rows) == {7}
    assert payments.unpaid_suspects(db, TODAY, lookback_days=365)  # 범위를 넓히면 1번도 잡힌다
    assert 1 in _ids(payments.unpaid_suspects(db, TODAY, lookback_days=365))


def test_us_and_trademark(db):
    db.add_all([
        # 미국: 등록 2023-01-15 + 42개월 = 2026-07-15 (17일 지남)
        KR(1, reg=date(2023, 1, 15), country="미국"),
        # 상표: 등록 2016-07-01 + 10년 = 2026-07-01 갱신 (갱신 원장 있음 → 제외)
        KR(2, reg=date(2016, 7, 1), kind="상표"),
        REG(2, kind="상표", content="상표 갱신", written=date(2026, 6, 15)),
    ])
    db.commit()
    rows = payments.unpaid_suspects(db, TODAY)
    assert _ids(rows) == {1}
    assert rows[0]["due_date"] == date(2026, 7, 15) and rows[0]["year_no"] == 1


def test_sorted_oldest_first(db):
    db.add_all([KR(1, reg=date(2020, 7, 1)), KR(2, reg=date(2020, 3, 1)), KR(3)])
    db.commit()
    assert [r["no"] for r in payments.unpaid_suspects(db, TODAY)] == [2, 3, 1]


@pytest.mark.parametrize("content,agent,expected", [
    ("9년차 연차료", None, True), ("등록유지료", None, True), ("존속기간 갱신", None, True),
    ("의견서", "지로", True), ("기타", " 마크 프로 ", True), ("의견서", "가나특허", False), (None, None, False),
])
def test_is_payment_entry(content, agent, expected):
    assert payments.is_payment_entry(LedgerEntry(ledger="REG", content=content, agent_text=agent)) is expected
