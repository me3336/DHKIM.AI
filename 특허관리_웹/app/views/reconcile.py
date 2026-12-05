"""대사 화면 (WP4) — 엑셀 '대사' 시트 재현.

- 제목 '◈ 산업재산권 - YYYY.MM.DD'
- 상태별 건수표 (구분 × 상태, COUNTIF)
- 금액표: 구분 × (특허권(등록) / 출원중) — 장부(수기 입력, reconcile_book) / 경영지원 / 차이
  경영지원 = 해당 상태 건의 출원비용(R) 합계 (costs.reconcile_table, 엑셀 대사 시트와 동일 기준)
- POST /reconcile/book : 장부 금액 저장 (finance+, 감사로그)
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Any

from flask import Blueprint, jsonify, render_template, request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.roles import require_role
from app.db import get_session
from app.models import KINDS, STATUSES, Patent, ReconcileBook
from app.services import audit

bp = Blueprint("reconcile", __name__, url_prefix="/reconcile")

SCOPES: tuple[str, ...] = ("등록", "출원중")
SCOPE_STATUS = {"등록": "등록", "출원중": "출원"}           # 범위 → 특허 상태
KIND_RIGHT = {"특허": "특허권", "실용신안": "실용신안권", "디자인": "디자인권", "상표": "상표권"}
BASIS_NOTE = "경영지원 = 해당 상태 건의 출원비용(R) 합계, 엑셀 대사 시트와 동일 기준"


def scope_label(kind: str, scope: str) -> str:
    """'특허권(등록)' / '특허 출원중'."""
    return f"{KIND_RIGHT.get(kind, kind)}(등록)" if scope == "등록" else f"{kind} 출원중"


def status_counts(s: Session) -> dict[str, dict[str, int]]:
    """구분 → {상태: 건수} (삭제 제외, 빈 상태는 '미정')."""
    out: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    rows = s.execute(select(Patent.kind, Patent.status, func.count()).where(Patent.deleted_at.is_(None))
                     .group_by(Patent.kind, Patent.status))
    for kind, status, n in rows:
        out[kind][status or "미정"] += int(n)
    return {k: dict(v) for k, v in out.items()}


def book_amounts(s: Session) -> dict[tuple[str, str], int | None]:
    return {(b.kind, b.scope): b.book_amount for b in s.scalars(select(ReconcileBook))}


def system_amounts(s: Session) -> tuple[dict[tuple[str, str], int], str | None]:
    """(kind, scope) → 경영지원 금액. costs.reconcile_table 이 아직 없으면 ({}, 안내문)."""
    from app.services import costs
    try:
        table = costs.reconcile_table(s)
    except NotImplementedError:
        return {}, "비용 계산 서비스가 아직 준비되지 않아 경영지원 금액을 표시할 수 없습니다."
    out: dict[tuple[str, str], int] = {}
    for r in table or []:
        if r.get("scope") in SCOPES and r.get("kind"):
            out[(r["kind"], r["scope"])] = int(r.get("system_amount") or 0)
    return out, None


def kind_order() -> tuple[str, ...]:
    """엑셀 대사 시트 순서 (특허·실용신안·상표·디자인) — costs 에 정의돼 있으면 그것을 따른다."""
    from app.services import costs
    order = tuple(getattr(costs, "RECONCILE_KINDS", ()) or ())
    return order + tuple(k for k in KINDS if k not in order)


def build_rows(s: Session) -> tuple[list[dict[str, Any]], str | None]:
    """금액표 행: kind, scope, label, status, count, book_amount, system_amount, diff."""
    counts = status_counts(s)
    books = book_amounts(s)
    system, warn = system_amounts(s)
    rows = []
    for kind in kind_order():
        for scope in SCOPES:
            st = SCOPE_STATUS[scope]
            book = books.get((kind, scope))
            sysv = system.get((kind, scope)) if not warn else None
            diff = None
            if book is not None and sysv is not None:
                diff = book - sysv
            rows.append({
                "kind": kind, "scope": scope, "label": scope_label(kind, scope), "status": st,
                "count": counts.get(kind, {}).get(st, 0),
                "book_amount": book, "system_amount": sysv, "diff": diff,
            })
    return rows, warn


@bp.get("/")
@require_role("finance")
def index():
    """대사 화면."""
    s = get_session()
    rows, warn = build_rows(s)
    counts = status_counts(s)
    present = [st for st in STATUSES if any(st in c for c in counts.values())]
    extra = sorted({st for c in counts.values() for st in c} - set(STATUSES))
    status_cols = present + extra
    col_totals = {st: sum(c.get(st, 0) for c in counts.values()) for st in status_cols}
    if request.args.get("format") == "json":
        return jsonify(rows=rows, counts=counts, warning=warn, basis=BASIS_NOTE)
    totals = {
        "book_amount": sum(r["book_amount"] or 0 for r in rows),
        "system_amount": sum(r["system_amount"] or 0 for r in rows) if not warn else None,
    }
    totals["diff"] = (totals["book_amount"] - totals["system_amount"]) if totals["system_amount"] is not None else None
    return render_template(
        "reconcile/index.html", title="대사", heading=f"◈ 산업재산권 - {date.today():%Y.%m.%d}",
        rows=rows, counts=counts, status_cols=status_cols, col_totals=col_totals, kinds=kind_order(), warning=warn,
        basis=BASIS_NOTE, totals=totals,
    )


@bp.post("/book")
@require_role("finance")
def save_book():
    """장부 금액 저장. body: {kind, scope, book_amount} (빈 값 = 지움). 응답에 차이 포함."""
    from app.views.ledger import ValidationError, parse_money

    s = get_session()
    body = request.get_json(silent=True) or request.form.to_dict()
    kind = (body.get("kind") or "").strip()
    scope = (body.get("scope") or "").strip()
    if kind not in KINDS or scope not in SCOPES:
        return jsonify(error="invalid", message="구분/범위가 올바르지 않습니다."), 400
    try:
        amount = parse_money(body.get("book_amount"), "장부")
    except ValidationError as err:
        return jsonify(error="invalid", message=str(err)), 400
    row = s.get(ReconcileBook, (kind, scope))
    old = row.book_amount if row else None
    if row is None:
        row = ReconcileBook(kind=kind, scope=scope, book_amount=amount)
        s.add(row)
    else:
        row.book_amount = amount
    if old != amount:
        audit.log(s, "reconcile_book", f"{kind}/{scope}", "update" if old is not None else "create",
                  field="book_amount", old=old, new=amount)
    s.commit()
    system, warn = system_amounts(s)
    sysv = system.get((kind, scope)) if not warn else None
    diff = amount - sysv if amount is not None and sysv is not None else None
    return jsonify(ok=True, kind=kind, scope=scope, book_amount=amount, system_amount=sysv, diff=diff)
