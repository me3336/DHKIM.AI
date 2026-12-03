"""존속만료일·연차료 다음 납기 계산 (DESIGN §3, 원본 VBA '기한관리갱신' 이식) — 담당: WP2.

규칙 요약
- 존속만료일: term_rule (특허·디자인 출원+20y, 실용신안 출원+10y, 상표 등록+10y 단위 갱신=무기한)
  · 상표는 고정 만료일이 없으므로 expiry_date = 다음 갱신일(오늘 이후 첫 등록일+10y×k)
- 다음 납기 (status='등록'만):
  · 상표: 등록일+10y×k 중 오늘 이후 첫 날 (year_no = k)
  · 미국: 등록일+42/90/138개월 중 오늘 이후 첫 날 (year_no = 1/2/3), 없으면 note='유지료 완납(11.5년 경과)'
  · 한국·일본·대만: 등록일 응당일, 최소 등록일+3y (start_year=4)
  · 중국: 출원일 응당일 / 독일·유럽: 출원일 응당일 3년차부터 (start_year=3 → 최소 출원일+2y)
  · 연차 번호 year_no = (납기 - 기준일)의 경과 연수 + 1
  · PCT·규칙 없음: note='해당없음'
  · 다음 납기 > 존속만료일 → note='존속기간 만료(예정) - 연차료 없음' (next_due=None)
  · 기준일 누락 → note='등록일 누락' / '출원일 누락'
  · deadline_ack(state='납부완료') 가 있는 회차는 다음 회차로 넘김
  · 2/29 응당일은 평년에 2/28 로 처리
- dday = (next_due - today).days
- band: 'overdue'(dday<0) | 'd30'(0~30) | 'd90'(31~90) | 'later'(>90) | 'none'(next_due 없음)

원본 VBA 와 같이 "오늘 이후 첫 회차"를 다음 납기로 잡으므로 기본값으로는 기한 경과(overdue)가 생기지 않는다.
rules["grace_days"](기본 0)를 주면 오늘-grace_days 이후의 미납(ack 없는) 회차부터 보므로 경과 건이 나타난다.
"""
from __future__ import annotations

import calendar
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Iterable, Iterator, Literal

from sqlalchemy.orm import Session

from app.models import AnnuityRule, DeadlineAck, Patent, TermRule

Band = Literal["overdue", "d30", "d90", "later", "none"]
BANDS: tuple[str, ...] = ("overdue", "d30", "d90", "later", "none")
BAND_LABELS = {"overdue": "기한 경과", "d30": "30일 이내", "d90": "90일 이내", "later": "90일 이후", "none": "해당없음"}

NOTE_NA = "해당없음"
NOTE_US_DONE = "유지료 완납(11.5년 경과)"
NOTE_EXPIRED = "존속기간 만료(예정) - 연차료 없음"
NOTE_NO_REG = "등록일 누락"
NOTE_NO_FILE = "출원일 누락"
NOTE_NOT_REGISTERED = "등록 상태 아님"
PAID_STATE = "납부완료"


@dataclass
class DeadlineInfo:
    """특허 1건의 기한 계산 결과."""
    patent_id: int
    expiry_date: date | None     # 존속만료일 (상표는 다음 갱신일 또는 None=무기한)
    next_due: date | None        # 다음 납기
    year_no: int | None          # 연차 번호 (미국은 1/2/3 회차, 상표는 갱신 회차)
    dday: int | None             # next_due - today (일)
    note: str                    # '해당없음', '등록일 누락', '유지료 완납(11.5년 경과)' 등
    band: Band                   # 'overdue' | 'd30' | 'd90' | 'later' | 'none'


def band_for(dday: int | None) -> Band:
    """D-day → 색 구간. (계약: 이 경계값은 UI 색과 알림 카운트가 공유)"""
    if dday is None:
        return "none"
    if dday < 0:
        return "overdue"
    if dday <= 30:
        return "d30"
    if dday <= 90:
        return "d90"
    return "later"


# ───────────────────────── 날짜 헬퍼 ─────────────────────────
def add_months(d: date, months: int) -> date:
    """d + months 개월 (말일 보정: 1/31+1M → 2/28·29, 2/29+12M → 2/28)."""
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def add_years(d: date, years: int) -> date:
    """d + years 년 (2/29 → 평년 2/28)."""
    return add_months(d, 12 * years)


def _years_between(a: date, b: date) -> int:
    """a→b 경과 만 연수."""
    n = b.year - a.year
    if (b.month, b.day) < (a.month, a.day):
        n -= 1
    return n


# ───────────────────────── 규칙 해석 ─────────────────────────
def find_rule(rules: dict, country: str | None, kind: str | None) -> AnnuityRule | None:
    """연차료 규칙 조회. 우선순위 (country, kind) > (NULL, kind) > (country, NULL)."""
    annuity = [r for r in rules.get("annuity", []) if getattr(r, "active", True)]
    for want_c, want_k in ((country, kind), (None, kind), (country, None)):
        if want_c is None and want_k is None:
            continue
        for r in annuity:
            if r.country == want_c and r.kind == want_k:
                return r
    return None


def _base_date(patent: Patent, base: str) -> date | None:
    return patent.reg_date if base == "REG" else patent.filed_date


def _missing_note(base: str) -> str:
    return NOTE_NO_REG if base == "REG" else NOTE_NO_FILE


def _cycles(rule: AnnuityRule, base: date, start_from: date) -> Iterator[tuple[date, int, str]]:
    """start_from 이후(포함) 회차를 오름차순으로 (due, year_no, label). US 는 유한, 나머지는 무한."""
    if rule.rule == "US_MAINT":
        months = rule.months or [42, 90, 138]
        for i, m in enumerate(months, start=1):
            due = add_months(base, m)
            if due >= start_from:
                yield due, i, f"{m / 12:g}년"
        return
    if rule.rule == "TM_RENEW":
        step = (rule.months or [120])[0]
        k = max(1, (start_from.year - base.year) * 12 // step - 1)
        while True:
            due = add_months(base, step * k)
            if due >= start_from:
                yield due, k, f"{k}회 갱신"
            k += 1
    if rule.rule == "YEARLY":
        nmin = max(1, (rule.start_year or 2) - 1)   # start_year=4 → 기준일+3y, 3 → +2y, 없음 → +1y
        n = max(nmin, start_from.year - base.year - 1)
        while True:
            due = add_years(base, n)
            if due >= start_from:
                yield due, n + 1, f"{n + 1}년차"
            n += 1
    return  # NONE


def term_expiry(patent: Patent, rules: dict, today: date) -> date | None:
    """존속만료일. 상표(REG 기준)는 다음 갱신일(오늘 이후 첫 등록일+years×k)."""
    term: TermRule | None = rules.get("term", {}).get(patent.kind)
    if term is None:
        return None
    base = _base_date(patent, term.base)
    if base is None:
        return None
    if term.base == "REG":  # 상표: 무기한 갱신 → 다음 갱신일
        k = 1
        while add_years(base, term.years * k) < today:
            k += 1
        return add_years(base, term.years * k)
    return add_years(base, term.years)


def _paid_dates(acks: Iterable[DeadlineAck] | None) -> set[date]:
    return {a.due_date for a in (acks or []) if a.state == PAID_STATE}


def _resolve(patent: Patent, rules: dict, today: date):
    """(rule, base_date, expiry, note) — note 가 있으면 납기 계산 불가."""
    expiry = term_expiry(patent, rules, today)
    if patent.status != "등록":
        return None, None, expiry, NOTE_NOT_REGISTERED
    rule = find_rule(rules, patent.country, patent.kind)
    if rule is None or rule.rule == "NONE":
        return None, None, expiry, NOTE_NA
    base = _base_date(patent, rule.base)
    if base is None:
        return rule, None, expiry, _missing_note(rule.base)
    return rule, base, expiry, ""


def _is_term_capped(patent: Patent, rule: AnnuityRule, rules: dict) -> bool:
    """존속만료일로 연차료를 자르는가 (상표 갱신은 무기한 → 자르지 않음)."""
    term = rules.get("term", {}).get(patent.kind)
    return rule.rule != "TM_RENEW" and not (term is not None and term.base == "REG")


# ───────────────────────── 공개 API ─────────────────────────
def compute(
    patent: Patent,
    rules: dict,
    today: date,
    acks: Iterable[DeadlineAck] | None = None,
) -> DeadlineInfo:
    """특허 1건 계산 (순수 함수 — DB 접근 금지).

    rules: {"term": {kind: TermRule}, "annuity": [AnnuityRule, ...], "grace_days": int(선택)}
    acks : 해당 특허의 deadline_ack 목록.
    """
    rule, base, expiry, note = _resolve(patent, rules, today)

    def _none(n: str) -> DeadlineInfo:
        return DeadlineInfo(patent.id, expiry, None, None, None, n, "none")

    if note:
        return _none(note)
    paid = _paid_dates(acks)
    start_from = date.fromordinal(today.toordinal() - int(rules.get("grace_days", 0) or 0))
    capped = _is_term_capped(patent, rule, rules)
    for due, year_no, _label in _cycles(rule, base, start_from):
        if capped and expiry is not None and due > expiry:
            return _none(NOTE_EXPIRED)
        if due in paid:
            continue
        dday = (due - today).days
        if not capped:  # 상표: 존속만료일 = 다음 갱신일
            expiry = due
        return DeadlineInfo(patent.id, expiry, due, year_no, dday, "", band_for(dday))
    # 유한 회차(미국) 소진
    return _none(NOTE_US_DONE if rule.rule == "US_MAINT" else NOTE_NA)


def deadline_schedule(patent: Patent, rules: dict, today: date, years_ahead: int = 2,
                      acks: Iterable[DeadlineAck] | None = None) -> list[dict]:
    """오늘(-grace_days)부터 today+years_ahead 년까지의 납기 목록 (상세 타임라인·예측용).

    반환: [{"due_date": date, "year_no": int, "label": "9년차"|"3.5년"|"1회 갱신",
            "dday": int, "band": Band, "paid": bool, "ack_state": str|None}]
    존속만료일을 넘는 회차는 포함하지 않는다. 계산 불가(미등록·규칙없음·기준일 누락)면 [].
    """
    rule, base, expiry, note = _resolve(patent, rules, today)
    if note:
        return []
    ack_map = {a.due_date: a.state for a in (acks or [])}
    start_from = date.fromordinal(today.toordinal() - int(rules.get("grace_days", 0) or 0))
    until = add_years(today, years_ahead)
    capped = _is_term_capped(patent, rule, rules)
    out: list[dict] = []
    for due, year_no, label in _cycles(rule, base, start_from):
        if due > until or (capped and expiry is not None and due > expiry):
            break
        dday = (due - today).days
        state = ack_map.get(due)
        out.append({"due_date": due, "year_no": year_no, "label": label, "dday": dday,
                    "band": band_for(dday), "paid": state == PAID_STATE, "ack_state": state})
    return out


def load_rules(session: Session) -> dict:
    """compute() 에 넘길 규칙 묶음 로드: {"term": {kind: TermRule}, "annuity": [AnnuityRule(active)]}."""
    return {
        "term": {r.kind: r for r in session.query(TermRule)},
        "annuity": list(session.query(AnnuityRule).filter(AnnuityRule.active.is_(True))),
    }


def load_acks(session: Session) -> dict[int, list[DeadlineAck]]:
    """{patent_id: [DeadlineAck...]} — 쿼리 1회."""
    out: dict[int, list[DeadlineAck]] = defaultdict(list)
    for a in session.query(DeadlineAck):
        out[a.patent_id].append(a)
    return out


def compute_all(session: Session, today: date | None = None, *, include_all: bool = False,
                rules: dict | None = None) -> list[DeadlineInfo]:
    """삭제되지 않은 특허의 기한 계산 (today 기본 = date.today()).

    기본은 status='등록' 건만(원본 기한관리 시트와 동일). include_all=True 면 전체 특허.
    정렬: next_due 오름차순(없는 건 뒤), 그다음 patent_id.
    """
    today = today or date.today()
    rules = rules or load_rules(session)
    acks = load_acks(session)
    q = session.query(Patent).filter(Patent.deleted_at.is_(None))
    if not include_all:
        q = q.filter(Patent.status == "등록")
    infos = [compute(p, rules, today, acks.get(p.id, [])) for p in q]
    infos.sort(key=lambda i: (i.next_due is None, i.next_due or date.max, i.patent_id))
    return infos


def band_counts(infos: Iterable[DeadlineInfo]) -> dict[str, int]:
    """{'overdue': n, 'd30': n, 'd90': n, 'later': n, 'none': n} — 각 구간 배타적."""
    out = {b: 0 for b in BANDS}
    for i in infos:
        out[i.band] += 1
    return out


def monthly_counts(infos: Iterable[DeadlineInfo], year: int) -> list[int]:
    """next_due 가 year 에 속하는 건수를 1~12월 리스트(길이 12)로. (원본 '올해 월별 연차료 예정 건수')"""
    out = [0] * 12
    for i in infos:
        if i.next_due is not None and i.next_due.year == year:
            out[i.next_due.month - 1] += 1
    return out
