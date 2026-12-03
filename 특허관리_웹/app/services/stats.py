"""집계·통계 — 담당: WP2.

- count_table : 특허리스트 1~12행 건수표 재현 (국가 × 구분 × 출원/등록).
                원본 COUNTIFS: 구분(C)=X, 국가(K)=행국가, 상태(D)='출원' 또는 '등록' (정확히 일치 — '공개' 미포함).
                원본 버그(실용신안 열이 E/M/F 열을 참조해 항상 0, 상표 등록이 국가 '한국' 하드코딩,
                합계행 일부가 PCT·유럽 행 누락)는 수정하고 footnotes 로 표기.
- status_counts : 상태별 건수 (빈 상태는 '(빈칸)')
- cost_pivot : 비용 피벗 (원장 기준)
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import KINDS, LEDGER_LABELS, Agent, Country, LedgerEntry, Patent

Axis = Literal["year", "country", "kind", "agent", "business_unit", "status", "month"]
LedgerSel = Literal["ALL", "APP", "REG"]
YearBasis = Literal["written", "paid"]
AXES: tuple[str, ...] = ("year", "month", "kind", "country", "agent", "business_unit", "status")

# 원본 특허리스트 건수표 행·열 순서
COUNT_COUNTRIES: tuple[str, ...] = ("한국", "독일", "미국", "중국", "일본", "대만", "PCT", "유럽")
COUNT_KINDS: tuple[str, ...] = ("특허", "실용신안", "디자인", "상표")
COUNT_SCOPES: tuple[str, ...] = ("출원", "등록")

COUNT_FOOTNOTES: tuple[str, ...] = (
    "출원/등록 판정은 원본 COUNTIFS 와 같이 상태가 정확히 '출원' / '등록' 인 건만 셉니다('공개' 등은 제외).",
    "원본 대비 수정: 실용신안 열이 엉뚱한 열(E·M·F)을 참조해 항상 0이던 오류를 고쳐 실제 실용신안 건수를 표시합니다.",
    "원본 대비 수정: 상표 '등록' 열이 국가를 '한국'으로 고정해 모든 행에 같은 값이 나오던 오류를 고쳐 행 국가별로 셉니다.",
    "원본 대비 수정: 총계 행의 실용신안·디자인·상표·소계 합계가 PCT·유럽 행을 빠뜨리던 오류를 고쳐 전체 국가를 합산합니다.",
)
UNKNOWN = "(미상)"
UNLINKED = "(미연결)"


def _countries(session: Session) -> list[str]:
    rows = [c.code for c in session.query(Country).order_by(Country.sort, Country.code)]
    return rows or list(COUNT_COUNTRIES)


def count_table(session: Session) -> dict:
    """국가×구분×(출원/등록) 건수표.

    반환:
      {"countries": ["한국", ...],                 # country.sort 순 (기본 한국,독일,미국,중국,일본,대만,PCT,유럽)
       "kinds": ["특허", "실용신안", "디자인", "상표"],
       "scopes": ["출원", "등록"],
       "cells": {(country, kind, "출원"|"등록"): int, ...},
       "rows": [{"country": str, "cells": {kind: {"출원": n, "등록": n}}, "출원": n, "등록": n}, ...],  # JSON 친화
       "row_totals": {country: {"출원": n, "등록": n}},
       "col_totals": {(kind, "출원"|"등록"): n},
       "col_totals_list": [{"kind": k, "출원": n, "등록": n}],
       "grand_total": {"출원": n, "등록": n},
       "other_countries": {국가: {"출원": n, "등록": n}},  # 표에 없는 국가(합계 미포함, 원본과 동일)
       "footnotes": [...], "notes": [...] (같은 내용)}
    """
    countries = _countries(session)
    cset = set(countries)
    cells: dict[tuple[str, str, str], int] = {(c, k, s): 0 for c in countries for k in COUNT_KINDS for s in COUNT_SCOPES}
    other: dict[str, dict[str, int]] = {}
    q = select(Patent.country, Patent.kind, Patent.status).where(
        Patent.deleted_at.is_(None), Patent.status.in_(COUNT_SCOPES), Patent.kind.in_(COUNT_KINDS)
    )
    for country, kind, status in session.execute(q):
        if country in cset:
            cells[(country, kind, status)] += 1
        else:
            o = other.setdefault(country or UNKNOWN, {"출원": 0, "등록": 0})
            o[status] += 1

    row_totals = {c: {s: sum(cells[(c, k, s)] for k in COUNT_KINDS) for s in COUNT_SCOPES} for c in countries}
    col_totals = {(k, s): sum(cells[(c, k, s)] for c in countries) for k in COUNT_KINDS for s in COUNT_SCOPES}
    grand = {s: sum(row_totals[c][s] for c in countries) for s in COUNT_SCOPES}
    rows = [
        {"country": c,
         "cells": {k: {s: cells[(c, k, s)] for s in COUNT_SCOPES} for k in COUNT_KINDS},
         **row_totals[c]}
        for c in countries
    ]
    return {
        "countries": countries,
        "kinds": list(COUNT_KINDS),
        "scopes": list(COUNT_SCOPES),
        "cells": cells,
        "rows": rows,
        "row_totals": row_totals,
        "col_totals": col_totals,
        "col_totals_list": [{"kind": k, **{s: col_totals[(k, s)] for s in COUNT_SCOPES}} for k in COUNT_KINDS],
        "grand_total": grand,
        "other_countries": other,
        "footnotes": list(COUNT_FOOTNOTES),
        "notes": list(COUNT_FOOTNOTES),
    }


def status_counts(session: Session) -> dict:
    """{"by_status": {상태: n}, "by_country": {국가: n}, "by_kind": {구분: n}, "total": n}.

    빈 값은 '(빈칸)'. 삭제 제외. by_status 는 code_status 순서(출원,공개,등록,…) 뒤에 기타.
    """
    from app.models import CodeStatus

    by_status: dict[str, int] = defaultdict(int)
    by_country: dict[str, int] = defaultdict(int)
    by_kind: dict[str, int] = defaultdict(int)
    total = 0
    for status, country, kind in session.execute(
        select(Patent.status, Patent.country, Patent.kind).where(Patent.deleted_at.is_(None))
    ):
        by_status[status or "(빈칸)"] += 1
        by_country[country or "(빈칸)"] += 1
        by_kind[kind or "(빈칸)"] += 1
        total += 1

    st_order = [c.name for c in session.query(CodeStatus).order_by(CodeStatus.sort)]
    c_order = _countries(session)

    def _ordered(d: dict[str, int], order: list[str]) -> dict[str, int]:
        out = {k: d[k] for k in order if k in d}
        out.update({k: v for k, v in sorted(d.items()) if k not in out})
        return out

    return {
        "by_status": _ordered(by_status, st_order),
        "by_country": _ordered(by_country, c_order),
        "by_kind": _ordered(by_kind, list(KINDS)),
        "total": total,
    }


def cost_pivot(session: Session, axis: Axis, ledger: LedgerSel = "ALL", year_basis: YearBasis = "written",
               year_from: int | None = None, year_to: int | None = None) -> dict:
    """비용 피벗 (원장 행 단위, 삭제 제외).

    axis       : 행 축 ('year','month','kind','country','agent','business_unit','status')
                 country/business_unit/status 는 원장 (kind,no) 로 찾은 특허(대표행)의 값, 못 찾으면 '(미연결)'.
                 status 는 특허의 현재 상태. agent 는 원장 대리인(agent.name, 없으면 agent_text).
    ledger     : 'ALL' | 'APP' | 'REG'
    year_basis : 'written'(작성일) | 'paid'(입금일) — 연도/월 축과 year_from/to 필터의 기준일
    year_from/to: 포함 범위. 지정 시 기준일이 없는 행은 제외.
    반환:
      {"axis", "ledger", "year_basis", "year_from", "year_to",
       "columns": [{"key": "APP", "label": "출원"}, {"key": "REG", "label": "등록"}, {"key": "total", "label": "합계"}],
                  # ledger='APP'/'REG' 면 해당 원장 + total
       "rows": [{"key": str, "APP": int, "REG": int, "total": int, "count": int}],
       "totals": {"APP": int, "REG": int, "total": int, "count": int},
       "total": (totals 와 동일 — 구 계약 별칭),
       "chart": {"labels": [key...], "datasets": [{"key": "APP", "label": "출원", "data": [...]}, ...]}}
    """
    if axis not in AXES:
        raise ValueError(f"알 수 없는 축: {axis}")
    if ledger not in ("ALL", "APP", "REG"):
        raise ValueError(f"알 수 없는 원장: {ledger}")
    if year_basis not in ("written", "paid"):
        raise ValueError(f"알 수 없는 연도 기준: {year_basis}")

    q = select(LedgerEntry).where(LedgerEntry.deleted_at.is_(None))
    if ledger != "ALL":
        q = q.where(LedgerEntry.ledger == ledger)
    entries = list(session.scalars(q))

    pmap: dict[tuple[str, int], Patent] = {}
    if axis in ("country", "business_unit", "status"):
        for p in session.scalars(select(Patent).where(Patent.deleted_at.is_(None))
                                 .order_by(Patent.dup_seq.desc())):
            pmap[(p.kind, p.no)] = p  # 마지막(가장 작은 dup_seq)이 대표
    agents = {a.id: a.name for a in session.query(Agent)} if axis == "agent" else {}

    def key_of(e: LedgerEntry) -> str:
        d = e.written_date if year_basis == "written" else e.paid_date
        if axis == "year":
            return str(d.year) if d else UNKNOWN
        if axis == "month":
            return f"{d.year:04d}-{d.month:02d}" if d else UNKNOWN
        if axis == "kind":
            return e.kind or UNKNOWN
        if axis == "agent":
            return agents.get(e.agent_id) or (e.agent_text or "").strip() or UNKNOWN
        p = pmap.get((e.kind, e.no))
        if p is None:
            return UNLINKED
        val = {"country": p.country, "business_unit": p.business_unit, "status": p.status}[axis]
        return val or UNKNOWN

    agg: dict[str, dict[str, int]] = {}
    for e in entries:
        d = e.written_date if year_basis == "written" else e.paid_date
        if year_from is not None or year_to is not None:
            if d is None:
                continue
            if year_from is not None and d.year < year_from:
                continue
            if year_to is not None and d.year > year_to:
                continue
        k = key_of(e)
        row = agg.setdefault(k, {"APP": 0, "REG": 0, "total": 0, "count": 0})
        amt = int(e.total or 0)
        row[e.ledger] += amt
        row["total"] += amt
        row["count"] += 1

    keys = list(agg)
    if axis in ("year", "month"):
        keys.sort(key=lambda k: (k == UNKNOWN, k))
    elif axis == "kind":
        order = {k: i for i, k in enumerate(KINDS)}
        keys.sort(key=lambda k: (order.get(k, 99), k))
    elif axis == "country":
        order = {k: i for i, k in enumerate(_countries(session))}
        keys.sort(key=lambda k: (order.get(k, 99), k))
    else:
        keys.sort(key=lambda k: (k in (UNKNOWN, UNLINKED), -agg[k]["total"], k))

    rows = [{"key": k, **agg[k]} for k in keys]
    totals = {f: sum(r[f] for r in rows) for f in ("APP", "REG", "total", "count")}
    led_keys = ["APP", "REG"] if ledger == "ALL" else [ledger]
    columns = [{"key": k, "label": LEDGER_LABELS[k]} for k in led_keys] + [{"key": "total", "label": "합계"}]
    chart = {
        "labels": keys,
        "datasets": [{"key": k, "label": LEDGER_LABELS[k], "data": [agg[x][k] for x in keys]} for k in led_keys],
    }
    return {
        "axis": axis, "ledger": ledger, "year_basis": year_basis,
        "year_from": year_from, "year_to": year_to,
        "columns": columns, "rows": rows, "totals": totals, "total": dict(totals), "chart": chart,
    }


def pivot_axes() -> list[dict[str, Any]]:
    """화면 선택지용 축 목록."""
    labels = {"year": "연도", "month": "월", "kind": "구분", "country": "국가", "agent": "대리인",
              "business_unit": "사업부", "status": "상태"}
    return [{"key": a, "label": labels[a]} for a in AXES]
