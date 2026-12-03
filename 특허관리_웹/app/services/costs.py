"""비용 계산 (DESIGN §3) — 담당: WP2.

규칙
- 출원비용 = Σ ledger_entry.total  where ledger='APP' and (no, kind) 일치, deleted_at IS NULL
- 등록비용 = patent.reg_cost_override 가 있으면 그 값,
             없으면 Σ total where ledger='REG' and (no, kind) 일치 and status_at = patent.status
- 집계는 patent_id 가 아니라 (kind, no) 문자열키 기준 (원본 SUMIFS 와 동일).
  같은 (kind,no) 에 dup_seq 중복 행이 있으면 원본처럼 모두 같은 값을 받는다.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import LedgerEntry, Patent, ReconcileBook

# 대사 시트 순서 (특허권·실용신안권·상표권·디자인권)
RECONCILE_KINDS: tuple[str, ...] = ("특허", "실용신안", "상표", "디자인")
RECONCILE_LABELS = {"특허": "특허권", "실용신안": "실용신안권", "상표": "상표권", "디자인": "디자인권"}
# scope → 마스터 상태 (원본 C열 SUMIFS 조건)
SCOPE_STATUS = {"등록": "등록", "출원중": "출원"}
# 대사 시트 상태별 COUNTIF 행 순서 (원본 A4:A11)
RECONCILE_STATUSES: tuple[str, ...] = ("거절", "공개", "등록", "이전", "출원", "취소", "포기", "소멸")


@dataclass(frozen=True)
class CostPair:
    """특허 1건의 비용 (원)."""
    app: int = 0                 # 출원비용
    reg: int = 0                 # 등록비용 (override 반영 후)
    reg_overridden: bool = False # reg 가 reg_cost_override 값인가

    @property
    def total(self) -> int:
        return self.app + self.reg


# ───────────────────────── 내부 집계 ─────────────────────────
def _app_sums(session: Session) -> dict[tuple[str, int], int]:
    """APP 원장 (kind, no) 별 합계 — GROUP BY 1회."""
    q = (
        select(LedgerEntry.kind, LedgerEntry.no, func.coalesce(func.sum(LedgerEntry.total), 0))
        .where(LedgerEntry.ledger == "APP", LedgerEntry.deleted_at.is_(None), LedgerEntry.no.is_not(None))
        .group_by(LedgerEntry.kind, LedgerEntry.no)
    )
    return {(k, n): int(s or 0) for k, n, s in session.execute(q)}


def _reg_sums(session: Session) -> dict[tuple[str, int, str | None], int]:
    """REG 원장 (kind, no, status_at) 별 합계 — GROUP BY 1회."""
    q = (
        select(LedgerEntry.kind, LedgerEntry.no, LedgerEntry.status_at,
               func.coalesce(func.sum(LedgerEntry.total), 0))
        .where(LedgerEntry.ledger == "REG", LedgerEntry.deleted_at.is_(None), LedgerEntry.no.is_not(None))
        .group_by(LedgerEntry.kind, LedgerEntry.no, LedgerEntry.status_at)
    )
    return {(k, n, st): int(s or 0) for k, n, st, s in session.execute(q)}


def _pair(app_sums, reg_sums, kind: str, no: int, status: str | None, override: int | None) -> CostPair:
    app = app_sums.get((kind, no), 0)
    if override is not None:
        return CostPair(app=app, reg=int(override), reg_overridden=True)
    return CostPair(app=app, reg=reg_sums.get((kind, no, status), 0), reg_overridden=False)


def _live_patents(session: Session) -> list[Patent]:
    return list(session.scalars(
        select(Patent).where(Patent.deleted_at.is_(None)).order_by(Patent.kind, Patent.no, Patent.dup_seq)
    ))


# ───────────────────────── 공개 API ─────────────────────────
def patent_costs(session: Session) -> dict[tuple[str, int], CostPair]:
    """삭제되지 않은 모든 특허의 비용을 한 번에 계산한다.

    반환: {(kind, no): CostPair}. 원장 2개를 GROUP BY 로 한 번씩만 읽는다(N+1 없음).
    등록비용은 (kind,no) 의 대표 특허(가장 작은 dup_seq, 보통 0)의 상태·override 기준.
    """
    app_sums = _app_sums(session)
    reg_sums = _reg_sums(session)
    out: dict[tuple[str, int], CostPair] = {}
    for p in _live_patents(session):  # dup_seq 오름차순 → 첫 행이 대표
        key = (p.kind, p.no)
        if key in out:
            continue
        out[key] = _pair(app_sums, reg_sums, p.kind, p.no, p.status, p.reg_cost_override)
    return out


def costs_for(session: Session, patent: Patent) -> CostPair:
    """특허 1건의 비용 (상세 화면용) — 이 행 자신의 상태·override 기준."""
    app = session.scalar(
        select(func.coalesce(func.sum(LedgerEntry.total), 0)).where(
            LedgerEntry.ledger == "APP", LedgerEntry.deleted_at.is_(None),
            LedgerEntry.kind == patent.kind, LedgerEntry.no == patent.no,
        )
    ) or 0
    if patent.reg_cost_override is not None:
        return CostPair(app=int(app), reg=int(patent.reg_cost_override), reg_overridden=True)
    status_cond = (LedgerEntry.status_at.is_(None) if patent.status is None
                   else LedgerEntry.status_at == patent.status)
    reg = session.scalar(
        select(func.coalesce(func.sum(LedgerEntry.total), 0)).where(
            LedgerEntry.ledger == "REG", LedgerEntry.deleted_at.is_(None),
            LedgerEntry.kind == patent.kind, LedgerEntry.no == patent.no, status_cond,
        )
    ) or 0
    return CostPair(app=int(app), reg=int(reg), reg_overridden=False)


def cost_breakdown(session: Session, patent: Patent) -> list[dict[str, Any]]:
    """비용 계산에 쓰인 원장 행 목록 + 포함 여부/사유 (상세 화면 '비용' 탭 설명용).

    반환: APP 행들(작성일순) 다음 REG 행들(작성일순), 각 행
      {"id","ledger","written_date","paid_date","agent_text","status_at","content","total",
       "included": bool, "reason": str}
    REG 행 제외 사유: 상태 불일치("상태 불일치: 원장 상태 'X' ≠ 현재 상태 'Y'") 또는
    override 적용("등록비용 수동값(override) 적용 — 원장 합계 미사용"). 합계는 cost_breakdown_summary().
    """
    s = cost_breakdown_summary(session, patent)
    return s["app_rows"] + s["reg_rows"]


def cost_breakdown_summary(session: Session, patent: Patent) -> dict[str, Any]:
    """cost_breakdown 의 행 + 합계.

    반환:
      {"app_rows": [row...], "reg_rows": [row...],
       "app_cost": int, "reg_cost": int, "reg_overridden": bool,
       "reg_ledger_sum": int,       # 상태 일치 REG 행 합계 (override 여부와 무관)
       "reg_excluded_sum": int,     # 상태 불일치로 빠진 REG 행 합계
       "override_note": str|None}
    """
    rows = list(session.scalars(
        select(LedgerEntry).where(
            LedgerEntry.deleted_at.is_(None), LedgerEntry.kind == patent.kind, LedgerEntry.no == patent.no,
        ).order_by(LedgerEntry.written_date, LedgerEntry.id)
    ))
    app_rows: list[dict] = []
    reg_rows: list[dict] = []
    app_cost = reg_sum = reg_excluded = 0
    overridden = patent.reg_cost_override is not None
    for e in rows:
        d = {
            "id": e.id, "ledger": e.ledger, "written_date": e.written_date, "paid_date": e.paid_date,
            "agent_text": e.agent_text, "status_at": e.status_at, "content": e.content,
            "total": e.total, "included": True, "reason": "",
        }
        if e.ledger == "APP":
            app_cost += e.total or 0
            app_rows.append(d)
            continue
        if e.status_at != patent.status:
            d["included"] = False
            d["reason"] = (f"상태 불일치: 원장 상태 '{e.status_at or '(빈칸)'}' ≠ "
                           f"현재 상태 '{patent.status or '(빈칸)'}'")
            reg_excluded += e.total or 0
        else:
            reg_sum += e.total or 0
            if overridden:
                d["included"] = False
                d["reason"] = "등록비용 수동값(override) 적용 — 원장 합계 미사용"
        reg_rows.append(d)
    return {
        "app_rows": app_rows,
        "reg_rows": reg_rows,
        "app_cost": app_cost,
        "reg_cost": int(patent.reg_cost_override) if overridden else reg_sum,
        "reg_overridden": overridden,
        "reg_ledger_sum": reg_sum,
        "reg_excluded_sum": reg_excluded,
        "override_note": patent.override_note,
    }


def ledger_totals(session: Session) -> dict[str, Any]:
    """원장 총계 (삭제 제외). 검증 기준: 원본 출원 K합 / 등록 K합.

    반환: {"APP": int, "REG": int, "ALL": int, "counts": {"APP": n, "REG": n}}
    """
    q = (
        select(LedgerEntry.ledger, func.coalesce(func.sum(LedgerEntry.total), 0), func.count(LedgerEntry.id))
        .where(LedgerEntry.deleted_at.is_(None))
        .group_by(LedgerEntry.ledger)
    )
    out: dict[str, Any] = {"APP": 0, "REG": 0, "counts": {"APP": 0, "REG": 0}}
    for led, s, n in session.execute(q):
        out[led] = int(s or 0)
        out["counts"][led] = int(n)
    out["ALL"] = out["APP"] + out["REG"]
    return out


def reconcile_table(session: Session) -> list[dict]:
    """대사 금액표 행 목록 (stub 계약 유지: list[dict]) — reconcile_full(session)["rows"] 와 동일.

    행: {"kind", "scope": "등록"|"출원중", "label", "count", "mgmt_amount", "system_amount",
         "book_amount": int|None, "diff": int|None}
    상태별 건수·합계까지 필요하면 reconcile_full() 사용.
    """
    return reconcile_full(session)["rows"]


def reconcile_full(session: Session) -> dict[str, Any]:
    """대사 표 전체 (DESIGN §1 대사 시트, §3 대사 규칙).

    반환:
      {"rows": [  # 구분 4종 × scope 2종, 원본 순서(특허·실용신안·상표·디자인)
          {"kind": "특허", "scope": "등록"|"출원중", "label": "특허권"|"출원중",
           "count": int,                 # 해당 kind·상태 특허 행 수
           "mgmt_amount": int,           # 경영지원 = Σ 출원비용(kind, status='등록' | '출원')
           "system_amount": int,         # mgmt_amount 와 동일(별칭)
           "book_amount": int|None,      # 장부(reconcile_book)
           "diff": int|None}],           # 장부 - 경영지원 (원본 D = B - C), 장부 없으면 None
       "status_rows": [{"status": "거절", "count": n}, ...],  # 원본 순서 8개 (+'말소'/'(빈칸)' 은 있을 때만, extra=True)
       "status_total": int,
       "totals": {"book_amount": int, "mgmt_amount": int, "diff": int}}
    원본처럼 경영지원 금액은 출원비용(R열)만 합산한다(등록비용 S열 미포함).
    """
    app_sums = _app_sums(session)
    patents = _live_patents(session)
    books = {(b.kind, b.scope): b.book_amount for b in session.query(ReconcileBook)}

    rows: list[dict] = []
    for kind in RECONCILE_KINDS:
        for scope, status in SCOPE_STATUS.items():
            hit = [p for p in patents if p.kind == kind and p.status == status]
            mgmt = sum(app_sums.get((p.kind, p.no), 0) for p in hit)  # 행마다 (dup 포함) — SUMIFS 와 동일
            book = books.get((kind, scope))
            rows.append({
                "kind": kind, "scope": scope,
                "label": RECONCILE_LABELS[kind] if scope == "등록" else "출원중",
                "count": len(hit),
                "mgmt_amount": mgmt, "system_amount": mgmt,
                "book_amount": book,
                "diff": (book - mgmt) if book is not None else None,
            })

    counts: dict[str, int] = {}
    for p in patents:
        k = p.status or "(빈칸)"
        counts[k] = counts.get(k, 0) + 1
    status_rows = [{"status": s, "count": counts.get(s, 0), "extra": False} for s in RECONCILE_STATUSES]
    for s in sorted(counts):
        if s not in RECONCILE_STATUSES:
            status_rows.append({"status": s, "count": counts[s], "extra": True})

    book_sum = sum(r["book_amount"] or 0 for r in rows)
    mgmt_sum = sum(r["mgmt_amount"] for r in rows)
    return {
        "rows": rows,
        "status_rows": status_rows,
        "status_total": sum(r["count"] for r in status_rows),
        "totals": {"book_amount": book_sum, "mgmt_amount": mgmt_sum, "diff": book_sum - mgmt_sum},
    }
