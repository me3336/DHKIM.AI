"""내년 연차료 예측 (DESIGN §3) — 담당: WP2.

추정 순서: ① 같은 건((kind,no)) REG 원장 중 content 에 '연차|유지|갱신' 포함된 가장 최근 행의 금액(total)
          ② 같은 국가 특허들의 그런 원장 행 금액 평균(반올림)
          ③ 없으면 '미상'(None)
결과는 모두 '추정' 표기, 국가·사업부별 합계는 forecast_summary().
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import LedgerEntry, Patent
from app.services import deadlines as dl

ANNUITY_KEYWORDS = ("연차", "유지", "갱신")
BASIS_LABELS = {"same_patent": "동일건 최근", "country_avg": "국가 평균", "unknown": "미상"}


def _is_annuity(content: str | None) -> bool:
    return bool(content) and any(k in content for k in ANNUITY_KEYWORDS)


def annuity_history(session: Session) -> tuple[dict[tuple[str, int], LedgerEntry], dict[str, int]]:
    """(동일건 최근 연차료 행 {(kind,no): LedgerEntry}, 국가 평균 {country: int})."""
    latest: dict[tuple[str, int], LedgerEntry] = {}
    rows = session.scalars(
        select(LedgerEntry).where(
            LedgerEntry.ledger == "REG", LedgerEntry.deleted_at.is_(None),
            LedgerEntry.no.is_not(None), LedgerEntry.total.is_not(None),
        )
    )
    hits = [e for e in rows if _is_annuity(e.content)]
    for e in hits:
        key = (e.kind, e.no)
        cur = latest.get(key)
        rank = (e.written_date or e.paid_date or date.min, e.id)
        if cur is None or rank > (cur.written_date or cur.paid_date or date.min, cur.id):
            latest[key] = e

    country_of: dict[tuple[str, int], str | None] = {}
    for kind, no, country in session.execute(
        select(Patent.kind, Patent.no, Patent.country).where(Patent.deleted_at.is_(None))
        .order_by(Patent.dup_seq.desc())
    ):
        country_of[(kind, no)] = country  # 대표행(가장 작은 dup_seq)이 마지막에 덮어씀
    sums: dict[str, list[int]] = defaultdict(list)
    for e in hits:
        c = country_of.get((e.kind, e.no))
        if c:
            sums[c].append(int(e.total))
    avg = {c: round(sum(v) / len(v)) for c, v in sums.items() if v}
    return latest, avg


def forecast_next_year(session: Session, year: int | None = None, today: date | None = None) -> list[dict]:
    """year(기본=올해+1)에 납기가 도래하는 등록 건의 예상 비용 목록.

    납기는 deadlines.deadline_schedule 기준(존속만료 이후 회차 제외, 납부완료 ack 회차도 포함해 예측).
    한 건에 해당 연도 납기가 여러 번이면 행도 여러 개.
    반환 행: {"patent_id", "kind", "no", "title", "country", "business_unit", "agent_name",
              "due_date": date, "year_no": int, "label": str,
              "est_amount": int|None, "estimate": int|None (별칭),
              "basis": "same_patent"|"country_avg"|"unknown",
              "basis_label": "동일건 최근"|"국가 평균"|"미상",
              "basis_ref": {"ledger_id", "written_date", "content"} | None}
    정렬: due_date, kind, no.
    """
    today = today or date.today()
    year = year or (today.year + 1)
    rules = dl.load_rules(session)
    latest, avg = annuity_history(session)
    # year 말일까지 포함되도록 기준일을 year 1/1 로, 1년치 회차 조회
    start = date(year, 1, 1)
    out: list[dict] = []
    patents = session.scalars(
        select(Patent).where(Patent.deleted_at.is_(None), Patent.status == "등록")
    )
    for p in patents:
        for item in dl.deadline_schedule(p, rules, start, years_ahead=1):
            if item["due_date"].year != year:
                continue
            ref = latest.get((p.kind, p.no))
            if ref is not None:
                est, basis = int(ref.total), "same_patent"
                basis_ref = {"ledger_id": ref.id, "written_date": ref.written_date, "content": ref.content}
            elif p.country in avg:
                est, basis, basis_ref = avg[p.country], "country_avg", None
            else:
                est, basis, basis_ref = None, "unknown", None
            out.append({
                "patent_id": p.id, "kind": p.kind, "no": p.no, "title": p.title,
                "country": p.country, "business_unit": p.business_unit, "agent_name": p.agent_name,
                "due_date": item["due_date"], "year_no": item["year_no"], "label": item["label"],
                "est_amount": est, "estimate": est,
                "basis": basis, "basis_label": BASIS_LABELS[basis], "basis_ref": basis_ref,
            })
    out.sort(key=lambda r: (r["due_date"], r["kind"], r["no"]))
    return out


def forecast_summary(rows: list[dict]) -> dict:
    """예측 행을 국가·사업부·월별로 합계.

    반환: {"by_country": [{"key", "count", "est_amount", "unknown_count"}],   # 금액 내림차순
           "by_business_unit": [...같은 형태],
           "by_month": [{"key": 1..12, "count", "est_amount", "unknown_count"}],  # 12개 고정
           "total": {"count", "est_amount", "unknown_count"}}
    est_amount 는 미상(None) 을 0 으로 보고 합산, unknown_count 로 미상 건수 표시.
    """
    def _group(keyfn) -> dict:
        g: dict = {}
        for r in rows:
            k = keyfn(r)
            d = g.setdefault(k, {"key": k, "count": 0, "est_amount": 0, "unknown_count": 0})
            d["count"] += 1
            if r["est_amount"] is None:
                d["unknown_count"] += 1
            else:
                d["est_amount"] += r["est_amount"]
        return g

    by_country = sorted(_group(lambda r: r["country"] or "(미상)").values(), key=lambda d: (-d["est_amount"], d["key"]))
    by_bu = sorted(_group(lambda r: r["business_unit"] or "(미상)").values(), key=lambda d: (-d["est_amount"], d["key"]))
    months = _group(lambda r: r["due_date"].month)
    by_month = [months.get(m, {"key": m, "count": 0, "est_amount": 0, "unknown_count": 0}) for m in range(1, 13)]
    total = {
        "count": len(rows),
        "est_amount": sum(r["est_amount"] or 0 for r in rows),
        "unknown_count": sum(1 for r in rows if r["est_amount"] is None),
    }
    return {"by_country": by_country, "by_business_unit": by_bu, "by_month": by_month, "total": total}
