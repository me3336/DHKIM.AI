"""연차료 '납부 확인 필요' 탐지 — 담당: WP8.

deadlines.compute 는 원본 VBA 와 같이 "오늘 이후 첫 회차"를 다음 납기로 잡으므로 기본값으로는 기한 경과가
생기지 않는다. 그래서 이미 지나간 회차를 실제로 냈는지는 원장으로 확인한다.

unpaid_suspects(): 등록 건마다 lookback_days(기본 180일) 안에 지나간 가장 최근 회차를 찾고,
  ① 같은 (kind, no) 의 등록(REG) 원장 행 중 작성일 또는 입금일이 [납기-180일, 오늘] 안에 있고
     내용에 '연차|유지|갱신' 이 있거나 대리인이 '지로'(특허청 직납)·'마크프로'(연차료 대행)인 행이 없고
  ② 그 회차에 deadline_ack(state='납부완료') 도 없으면
  → '납부 확인 필요' 후보. (확정적 기한 경과가 아니라 확인이 필요한 건)
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import LedgerEntry, Patent
from app.services import deadlines as dl

PAYMENT_KEYWORDS: tuple[str, ...] = ("연차", "유지", "갱신")
PAYMENT_AGENTS: tuple[str, ...] = ("지로", "마크프로")
MATCH_WINDOW_DAYS = 180   # 납기 몇 일 전부터의 원장 행을 납부 근거로 보나


def _norm_agent(v: str | None) -> str:
    return "".join((v or "").split()).lower()


def is_payment_entry(e: LedgerEntry) -> bool:
    """연차료·유지료·갱신료 납부로 볼 수 있는 원장 행인가."""
    content = e.content or ""
    if any(k in content for k in PAYMENT_KEYWORDS):
        return True
    agent = _norm_agent(e.agent_text) or _norm_agent(getattr(e.agent, "name", None))
    return any(a in agent for a in PAYMENT_AGENTS)


def _payment_index(session: Session) -> dict[tuple[str, int], list[LedgerEntry]]:
    """{(kind, no): [연차료성 REG 원장 행]} — 쿼리 1회."""
    out: dict[tuple[str, int], list[LedgerEntry]] = defaultdict(list)
    rows = session.scalars(
        select(LedgerEntry).where(
            LedgerEntry.ledger == "REG", LedgerEntry.deleted_at.is_(None), LedgerEntry.no.is_not(None),
        )
    )
    for e in rows:
        if is_payment_entry(e):
            out[(e.kind, e.no)].append(e)
    return out


def _has_payment(entries: list[LedgerEntry], due: date, today: date) -> bool:
    lo = due - timedelta(days=MATCH_WINDOW_DAYS)
    for e in entries:
        for d in (e.written_date, e.paid_date):
            if d is not None and lo <= d <= today:
                return True
    return False


def unpaid_suspects(session: Session, today: date | None = None, lookback_days: int = 180) -> list[dict]:
    """최근 지나간 회차의 납부 근거가 없는 등록 건 목록.

    반환 행: {"patent": Patent, "patent_id", "kind", "no", "title", "country", "reg_no", "reg_date",
              "business_unit", "agent_name", "due_date": date, "year_no": int, "label": str,
              "days_since": int (오늘 - 납기, 1 이상), "ack_state": str|None ('포기예정'/'검토중' 등)}
    정렬: 납기 오래된 순 → kind, no.
    """
    today = today or date.today()
    start = today - timedelta(days=int(lookback_days))
    rules = dl.load_rules(session)
    acks = dl.load_acks(session)
    pays = _payment_index(session)
    years_ahead = max(1, int(lookback_days) // 365 + 1)

    out: list[dict] = []
    patents = session.scalars(
        select(Patent).where(Patent.deleted_at.is_(None), Patent.status == "등록")
    )
    for p in patents:
        sched = dl.deadline_schedule(p, rules, start, years_ahead=years_ahead, acks=acks.get(p.id, []))
        past = [it for it in sched if start <= it["due_date"] < today]
        if not past:
            continue
        last = past[-1]   # 가장 최근에 지나간 회차
        if last["paid"]:
            continue
        if _has_payment(pays.get((p.kind, p.no), []), last["due_date"], today):
            continue
        out.append({
            "patent": p, "patent_id": p.id, "kind": p.kind, "no": p.no, "title": p.title,
            "country": p.country, "reg_no": p.reg_no, "reg_date": p.reg_date,
            "business_unit": p.business_unit, "agent_name": p.agent_name,
            "due_date": last["due_date"], "year_no": last["year_no"], "label": last["label"],
            "days_since": (today - last["due_date"]).days, "ack_state": last["ack_state"],
        })
    out.sort(key=lambda r: (r["due_date"], r["kind"] or "", r["no"] or 0))
    return out
