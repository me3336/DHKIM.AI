"""WP2 — 기한(연차료·존속기간) 계산 테스트. compute 는 순수 함수라 DB 없이 규칙 객체로 검증."""
from __future__ import annotations

from datetime import date

import pytest

from app.models import AnnuityRule, DeadlineAck, Patent, TermRule
from app.services import deadlines as dl

TODAY = date(2026, 12, 3)


def _rules(grace: int = 0) -> dict:
    term = {
        "특허": TermRule(kind="특허", base="FILE", years=20),
        "디자인": TermRule(kind="디자인", base="FILE", years=20),
        "실용신안": TermRule(kind="실용신안", base="FILE", years=10),
        "상표": TermRule(kind="상표", base="REG", years=10),
    }
    ann = [
        AnnuityRule(country="한국", kind=None, base="REG", rule="YEARLY", start_year=4, active=True),
        AnnuityRule(country="일본", kind=None, base="REG", rule="YEARLY", start_year=4, active=True),
        AnnuityRule(country="대만", kind=None, base="REG", rule="YEARLY", start_year=4, active=True),
        AnnuityRule(country="미국", kind=None, base="REG", rule="US_MAINT", months_json="[42, 90, 138]", active=True),
        AnnuityRule(country="중국", kind=None, base="FILE", rule="YEARLY", start_year=None, active=True),
        AnnuityRule(country="독일", kind=None, base="FILE", rule="YEARLY", start_year=3, active=True),
        AnnuityRule(country="유럽", kind=None, base="FILE", rule="YEARLY", start_year=3, active=True),
        AnnuityRule(country="PCT", kind=None, base="FILE", rule="NONE", active=True),
        AnnuityRule(country=None, kind="상표", base="REG", rule="TM_RENEW", months_json="[120]", active=True),
    ]
    r = {"term": term, "annuity": ann}
    if grace:
        r["grace_days"] = grace
    return r


def P(country="한국", kind="특허", status="등록", filed=None, reg=None, pid=1) -> Patent:
    return Patent(id=pid, kind=kind, no=pid, dup_seq=0, status=status, country=country,
                  filed_date=filed, reg_date=reg)


def ack(due, state="납부완료", pid=1):
    return DeadlineAck(patent_id=pid, due_date=due, state=state)


# ───────────── 날짜 헬퍼 ─────────────
def test_add_years_leap_day():
    assert dl.add_years(date(2024, 2, 29), 1) == date(2025, 2, 28)
    assert dl.add_years(date(2024, 2, 29), 4) == date(2028, 2, 29)
    assert dl.add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert dl.add_months(date(2020, 3, 15), 42) == date(2023, 9, 15)


# ───────────── 한국/일본/대만 ─────────────
def test_kr_anniversary_and_year_no():
    # 원본 기한관리 예: 등록 2018-12-03 → 2026-12-03 9년차, D-0 기준 D-day
    info = dl.compute(P(filed=date(2018, 6, 11), reg=date(2018, 12, 3)), _rules(), date(2026, 11, 30))
    assert info.next_due == date(2026, 12, 3)
    assert info.year_no == 9
    assert info.dday == 3 and info.band == "d30"
    assert info.expiry_date == date(2038, 6, 11)
    assert info.note == ""


def test_kr_minimum_reg_plus_3y():
    # 최근 등록 → 첫 납기는 등록일+3y(4년차)
    info = dl.compute(P(filed=date(2024, 1, 1), reg=date(2025, 5, 10)), _rules(), TODAY)
    assert info.next_due == date(2028, 5, 10)
    assert info.year_no == 4
    assert info.band == "later"


def test_due_today_is_d30_dday0():
    info = dl.compute(P(filed=date(2010, 1, 1), reg=date(2015, 12, 3)), _rules(), TODAY)
    assert info.next_due == TODAY and info.dday == 0 and info.band == "d30"


def test_jp_tw_same_rule():
    for c in ("일본", "대만"):
        info = dl.compute(P(country=c, filed=date(2013, 1, 1), reg=date(2015, 12, 4)), _rules(), TODAY)
        assert info.next_due == date(2026, 12, 4) and info.year_no == 12


def test_leap_day_anniversary():
    info = dl.compute(P(filed=date(2015, 1, 1), reg=date(2016, 2, 29)), _rules(), date(2027, 1, 10))
    assert info.next_due == date(2027, 2, 28)
    assert info.year_no == 12
    info2 = dl.compute(P(filed=date(2015, 1, 1), reg=date(2016, 2, 29)), _rules(), date(2028, 1, 10))
    assert info2.next_due == date(2028, 2, 29)


# ───────────── 중국 / 독일·유럽 ─────────────
def test_cn_from_filed_date():
    # 원본 예: 출원 2013-02-27 → 2027-02-27 15년차, 만료 2033-02-27
    info = dl.compute(P(country="중국", filed=date(2013, 2, 27), reg=date(2016, 3, 9)), _rules(), date(2026, 11, 30))
    assert info.next_due == date(2027, 2, 27)
    assert info.year_no == 15
    assert info.expiry_date == date(2033, 2, 27)
    assert info.dday == 89 and info.band == "d90"


def test_de_ep_from_third_year():
    # 출원 2025-06-01 → 3년차 납기 = 2027-06-01
    for c in ("독일", "유럽"):
        info = dl.compute(P(country=c, filed=date(2025, 6, 1), reg=date(2026, 1, 1)), _rules(), TODAY)
        assert info.next_due == date(2027, 6, 1) and info.year_no == 3


# ───────────── 미국 유지료 ─────────────
@pytest.mark.parametrize("today,due,idx", [
    (date(2026, 1, 1), date(2026, 4, 6), 1),   # 3.5년
    (date(2026, 4, 6), date(2026, 4, 6), 1),   # 당일
    (date(2026, 4, 7), date(2030, 4, 6), 2),   # 7.5년
    (date(2031, 1, 1), date(2034, 4, 6), 3),   # 11.5년
])
def test_us_maintenance_windows(today, due, idx):
    info = dl.compute(P(country="미국", filed=date(2020, 1, 1), reg=date(2022, 10, 6)), _rules(), today)
    assert info.next_due == due and info.year_no == idx


def test_us_all_paid_after_11_5_years():
    info = dl.compute(P(country="미국", filed=date(2001, 1, 1), reg=date(2010, 1, 5)), _rules(), TODAY)
    assert info.next_due is None and info.note == dl.NOTE_US_DONE and info.band == "none"


def test_us_original_sample():
    # 원본 예: 등록 2015-10-06 → 2027-04-06 (11.5년), 만료 2033-06-19
    info = dl.compute(P(country="미국", filed=date(2013, 6, 19), reg=date(2015, 10, 6)), _rules(), date(2026, 11, 30))
    assert info.next_due == date(2027, 4, 6) and info.year_no == 3 and info.dday == 127


# ───────────── 상표 ─────────────
def test_trademark_renewal():
    info = dl.compute(P(kind="상표", filed=date(2005, 1, 1), reg=date(2008, 3, 1)), _rules(), TODAY)
    assert info.next_due == date(2028, 3, 1)
    assert info.year_no == 2
    assert info.expiry_date == date(2028, 3, 1)   # 고정 만료 없음 → 다음 갱신일
    assert info.note == ""


def test_trademark_not_capped_by_term_and_ack_moves_expiry():
    p = P(kind="상표", filed=date(1980, 1, 1), reg=date(1985, 6, 1))
    info = dl.compute(p, _rules(), TODAY)
    assert info.next_due == date(2035, 6, 1) and info.year_no == 5
    info2 = dl.compute(p, _rules(), date(2035, 1, 1), [ack(date(2035, 6, 1))])
    assert info2.next_due == date(2045, 6, 1) and info2.expiry_date == date(2045, 6, 1)


def test_trademark_rule_wins_over_country_rule():
    # (NULL,상표) 가 (미국,NULL) 보다 우선
    info = dl.compute(P(country="미국", kind="상표", filed=date(2019, 1, 1), reg=date(2020, 5, 5)), _rules(), TODAY)
    assert info.next_due == date(2030, 5, 5) and info.year_no == 1


# ───────────── 존속기간 만료 cutoff ─────────────
def test_expiry_cutoff():
    # 출원 2007-01-10 → 만료 2027-01-10. 등록 2009-03-01 → 다음 응당일 2027-03-01 > 만료
    info = dl.compute(P(filed=date(2007, 1, 10), reg=date(2009, 3, 1)), _rules(), TODAY)
    assert info.next_due is None
    assert info.note == dl.NOTE_EXPIRED and info.band == "none"
    assert info.expiry_date == date(2027, 1, 10)


def test_utility_model_10y_term():
    info = dl.compute(P(kind="실용신안", filed=date(2017, 2, 1), reg=date(2017, 12, 15)), _rules(), TODAY)
    assert info.expiry_date == date(2027, 2, 1)
    assert info.next_due == date(2026, 12, 15) and info.year_no == 10


def test_due_equal_expiry_kept():
    info = dl.compute(P(filed=date(2007, 3, 1), reg=date(2009, 3, 1)), _rules(), TODAY)
    assert info.next_due == date(2027, 3, 1) and info.expiry_date == date(2027, 3, 1)


# ───────────── 해당없음·누락·상태 ─────────────
def test_pct_and_unknown_country():
    assert dl.compute(P(country="PCT", filed=date(2020, 1, 1)), _rules(), TODAY).note == dl.NOTE_NA
    i = dl.compute(P(country="브라질", filed=date(2020, 1, 1), reg=date(2021, 1, 1)), _rules(), TODAY)
    assert i.note == "해당없음" and i.band == "none" and i.next_due is None


def test_missing_base_dates():
    i = dl.compute(P(filed=date(2020, 1, 1), reg=None), _rules(), TODAY)
    assert i.note == "등록일 누락" and i.band == "none"
    i = dl.compute(P(country="중국", filed=None, reg=date(2020, 1, 1)), _rules(), TODAY)
    assert i.note == "출원일 누락" and i.expiry_date is None


def test_missing_filed_date_no_cutoff():
    # 출원일 누락이면 존속만료일 미상 → 연차료는 계산(자르지 않음)
    i = dl.compute(P(filed=None, reg=date(2020, 5, 1)), _rules(), TODAY)
    assert i.next_due == date(2027, 5, 1) and i.expiry_date is None


def test_only_registered():
    i = dl.compute(P(status="출원", filed=date(2024, 1, 1)), _rules(), TODAY)
    assert i.next_due is None and i.note == dl.NOTE_NOT_REGISTERED
    assert i.expiry_date == date(2044, 1, 1)


# ───────────── ack ─────────────
def test_ack_paid_skips_to_next_cycle():
    p = P(filed=date(2010, 1, 1), reg=date(2015, 12, 20))
    assert dl.compute(p, _rules(), TODAY).next_due == date(2026, 12, 20)
    i = dl.compute(p, _rules(), TODAY, [ack(date(2026, 12, 20))])
    assert i.next_due == date(2027, 12, 20) and i.year_no == 13


def test_ack_other_states_do_not_skip():
    p = P(filed=date(2010, 1, 1), reg=date(2015, 12, 20))
    for st in ("포기예정", "검토중"):
        assert dl.compute(p, _rules(), TODAY, [ack(date(2026, 12, 20), st)]).next_due == date(2026, 12, 20)


def test_us_ack_skip_and_exhaust():
    p = P(country="미국", filed=date(2015, 1, 1), reg=date(2015, 10, 6))
    i = dl.compute(p, _rules(), date(2026, 11, 30), [ack(date(2027, 4, 6))])
    assert i.next_due is None and i.note == dl.NOTE_US_DONE


def test_grace_days_makes_overdue_until_acked():
    p = P(filed=date(2010, 1, 1), reg=date(2015, 11, 20))
    assert dl.compute(p, _rules(), TODAY).next_due == date(2027, 11, 20)
    i = dl.compute(p, _rules(grace=180), TODAY)
    assert i.next_due == date(2026, 11, 20) and i.dday == -13 and i.band == "overdue"
    i = dl.compute(p, _rules(grace=180), TODAY, [ack(date(2026, 11, 20))])
    assert i.next_due == date(2027, 11, 20)


# ───────────── schedule / monthly ─────────────
def test_schedule_lists_and_cuts_at_expiry():
    p = P(filed=date(2007, 5, 1), reg=date(2010, 2, 1))
    s = dl.deadline_schedule(p, _rules(), TODAY, years_ahead=5, acks=[ack(date(2027, 2, 1))])
    assert [x["due_date"] for x in s] == [date(2027, 2, 1)]   # 2028-02-01 > 만료 2027-05-01
    assert s[0]["paid"] is True and s[0]["label"] == "18년차" and s[0]["ack_state"] == "납부완료"


def test_schedule_us_and_none():
    p = P(country="미국", filed=date(2020, 1, 1), reg=date(2022, 10, 6))
    s = dl.deadline_schedule(p, _rules(), date(2026, 1, 1), years_ahead=10)
    assert [x["label"] for x in s] == ["3.5년", "7.5년", "11.5년"]
    assert len(dl.deadline_schedule(p, _rules(), date(2026, 1, 1), years_ahead=3)) == 1
    assert dl.deadline_schedule(P(country="PCT"), _rules(), TODAY) == []


def test_monthly_counts():
    infos = [
        dl.DeadlineInfo(1, None, date(2027, 1, 5), 4, 33, "", "d90"),
        dl.DeadlineInfo(2, None, date(2027, 1, 9), 4, 37, "", "d90"),
        dl.DeadlineInfo(3, None, date(2027, 12, 1), 4, 363, "", "later"),
        dl.DeadlineInfo(4, None, date(2026, 12, 9), 4, 6, "", "d30"),
        dl.DeadlineInfo(5, None, None, None, None, "해당없음", "none"),
    ]
    m = dl.monthly_counts(infos, 2027)
    assert len(m) == 12 and m[0] == 2 and m[11] == 1 and sum(m) == 3
    assert dl.band_counts(infos) == {"overdue": 0, "d30": 1, "d90": 2, "later": 1, "none": 1}


# ───────────── DB 통합 ─────────────
def test_compute_all_with_seeded_rules(db):
    db.add_all([
        Patent(kind="특허", no=1, status="등록", country="한국", filed_date=date(2018, 6, 11), reg_date=date(2018, 12, 3)),
        Patent(kind="특허", no=2, status="출원", country="한국", filed_date=date(2025, 1, 1)),
        Patent(kind="특허", no=3, status="등록", country="미국", filed_date=date(2013, 6, 19), reg_date=date(2015, 10, 6)),
        Patent(kind="상표", no=1, status="등록", country="한국", filed_date=date(2005, 1, 1), reg_date=date(2008, 3, 1)),
        Patent(kind="특허", no=4, status="등록", country="PCT", filed_date=date(2020, 1, 1)),
    ])
    db.flush()
    p1 = db.query(Patent).filter_by(kind="특허", no=1).one()
    db.add(DeadlineAck(patent_id=p1.id, due_date=date(2026, 12, 3), state="납부완료"))
    from datetime import datetime
    db.add(Patent(kind="특허", no=5, status="등록", country="한국", reg_date=date(2020, 1, 1), deleted_at=datetime.now()))
    db.flush()
    infos = dl.compute_all(db, date(2026, 11, 30))
    assert len(infos) == 4   # 등록만, 삭제 제외
    by = {i.patent_id: i for i in infos}
    assert by[p1.id].next_due == date(2027, 12, 3)
    assert infos[-1].next_due is None   # 해당없음은 뒤로
    assert len(dl.compute_all(db, date(2026, 11, 30), include_all=True)) == 5
