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


QUARTER_LABELS = ("1분기", "2분기", "3분기", "4분기")
QUARTER_MONTHS = ("1~3월", "4~6월", "7~9월", "10~12월")


def quarterly_budget(session: Session, year: int, rows: list[dict], today: date | None = None) -> dict:
    """year 의 분기별 '예측 vs 진행된 비용'. 예산·예상은 등록 지급수수료(REG) 기준이다. 출원 투자(APP) 실적은 별도 열(app_actual)로만 두고 합산하지 않는다.

    rows: forecast_next_year(year=year) 결과(연차료 예상). 분기는 납기일(예상) / 원장 작성일(실적) 기준.
    실적은 REG 원장 합계(세액제외, 작성일 기준)를 연차료(content 에 연차·유지·갱신)와 기타로 나눈다.
    연차료 실적만 예상 연차료와 비교 가능하므로 달성률(act_annuity / est_amount)은 그것으로 계산한다.

    반환: {"year", "quarters": [{"q": 1..4, "label", "months", "state": "past|current|future",
            "est_amount", "est_count", "unknown_count",
            "act_annuity", "act_other", "act_total", "act_count",
            "diff"  # 예상-연차료 실적 (양수=아직 남은 예상액),
            "rate"  # 연차료 실적/예상 (%, 예상 0이면 None)}],
           "total": {같은 키 합계(q/label/months/state 제외), "cum": 분기별 누계는 각 분기의 cum_est/cum_act}}
    """
    today = today or date.today()
    qs = [{
        "q": i + 1, "label": QUARTER_LABELS[i], "months": QUARTER_MONTHS[i],
        "est_amount": 0, "est_count": 0, "unknown_count": 0,
        "act_annuity": 0, "act_other": 0, "act_count": 0, "app_actual": 0, "app_count": 0,
    } for i in range(4)]
    for r in rows:
        if r["due_date"].year != year:
            continue
        q = qs[(r["due_date"].month - 1) // 3]
        q["est_count"] += 1
        if r["est_amount"] is None:
            q["unknown_count"] += 1
        else:
            q["est_amount"] += int(r["est_amount"])
    ledger = session.scalars(
        select(LedgerEntry).where(
            LedgerEntry.ledger.in_(("REG", "APP")), LedgerEntry.deleted_at.is_(None),
            LedgerEntry.total.is_not(None), LedgerEntry.written_date.is_not(None),
        )
    )
    for e in ledger:
        if e.written_date.year != year:
            continue
        q = qs[(e.written_date.month - 1) // 3]
        if e.ledger == "APP":            # 출원 투자: 별도 열로만 보여 주고 등록 지출과 합산하지 않는다
            q["app_count"] += 1
            q["app_actual"] += int(e.total)
            continue
        q["act_count"] += 1
        q["act_annuity" if _is_annuity(e.content) else "act_other"] += int(e.total)

    cur_q = (today.month - 1) // 3 + 1
    cum_est = cum_act = 0
    for q in qs:
        q["act_total"] = q["act_annuity"] + q["act_other"]
        q["diff"] = q["est_amount"] - q["act_annuity"]
        q["rate"] = round(q["act_annuity"] / q["est_amount"] * 100) if q["est_amount"] else None
        if year < today.year or (year == today.year and q["q"] < cur_q):
            q["state"] = "past"
        elif year == today.year and q["q"] == cur_q:
            q["state"] = "current"
        else:
            q["state"] = "future"
        cum_est += q["est_amount"]
        cum_act += q["act_annuity"]
        q["cum_est"], q["cum_act"] = cum_est, cum_act
    total = {k: sum(q[k] for q in qs) for k in
             ("est_amount", "est_count", "unknown_count", "act_annuity", "act_other", "act_total", "act_count", "diff",
              "app_actual", "app_count")}
    total["rate"] = round(total["act_annuity"] / total["est_amount"] * 100) if total["est_amount"] else None
    return {"year": year, "quarters": qs, "total": total}


def _yoy(cur: int, prev: int | None) -> tuple[int | None, int | None]:
    """(증감액, 증감률%) — 전년 값이 없거나 0 이면 증감률은 None."""
    if prev is None or (cur == 0 and prev == 0):   # 자료가 없는 해끼리는 '변동 없음'이 아니라 비교 불가
        return None, None
    diff = cur - prev
    return diff, (round(diff / prev * 100) if prev else None)


def yearly_trend(session: Session, year: int, span: int = 5, today: date | None = None) -> dict:
    """year 로 끝나는 span 개 연도의 '출원 투자 / 등록 지급수수료' 실적과 전년 대비 추이.

    두 계정은 합산하지 않고 각각의 열로만 둔다. 실적은 원장 작성일·합계(세액제외) 기준.
    예상 연차료(est)는 올해 이후 연도에만 채우고(과거는 실적이 있으므로 None) 등록 지급수수료 쪽 참고값이다.
    첫 연도의 전년 대비도 계산되도록 한 해 앞부터 집계한다.

    반환: {"years": [{"year", "app", "app_count", "app_diff", "app_pct",
                      "reg", "reg_count", "reg_annuity", "reg_other", "reg_diff", "reg_pct",
                      "est", "est_unknown"}], "first": year-span+1, "last": year}
    """
    today = today or date.today()
    first = year - span + 1
    sums = {"APP": defaultdict(lambda: [0, 0]), "REG": defaultdict(lambda: [0, 0]), "ANN": defaultdict(int)}
    for e in session.scalars(
        select(LedgerEntry).where(
            LedgerEntry.deleted_at.is_(None), LedgerEntry.total.is_not(None), LedgerEntry.written_date.is_not(None),
        )
    ):
        y = e.written_date.year
        if y < first - 1 or y > year or e.ledger not in ("APP", "REG"):
            continue
        cell = sums[e.ledger][y]
        cell[0] += int(e.total)
        cell[1] += 1
        if e.ledger == "REG" and _is_annuity(e.content):
            sums["ANN"][y] += int(e.total)

    out = []
    prev_app = sums["APP"][first - 1][0] if (first - 1) in sums["APP"] else None
    prev_reg = sums["REG"][first - 1][0] if (first - 1) in sums["REG"] else None
    for y in range(first, year + 1):
        app, app_n = sums["APP"][y] if y in sums["APP"] else (0, 0)
        reg, reg_n = sums["REG"][y] if y in sums["REG"] else (0, 0)
        ann = sums["ANN"][y] if y in sums["ANN"] else 0
        est = est_unknown = None
        if y >= today.year:
            fr = forecast_next_year(session, year=y, today=today)
            est = sum(r["est_amount"] or 0 for r in fr)
            est_unknown = sum(1 for r in fr if r["est_amount"] is None)
        app_diff, app_pct = _yoy(app, prev_app)
        reg_diff, reg_pct = _yoy(reg, prev_reg)
        out.append({
            "year": y, "app": app, "app_count": app_n, "app_diff": app_diff, "app_pct": app_pct,
            "reg": reg, "reg_count": reg_n, "reg_annuity": ann, "reg_other": reg - ann,
            "reg_diff": reg_diff, "reg_pct": reg_pct, "est": est, "est_unknown": est_unknown,
        })
        prev_app, prev_reg = app, reg
    return {"years": out, "first": first, "last": year}
