"""데이터 점검 화면 — 가져오기에서 나온 data_issue 를 규칙별로 보고 처리한다 (WP1).

처리 방식
- 제안 적용 / 값 고쳐 적용: 이슈가 가리키는 특허·원장 필드에 값을 넣는다 (지원하는 열만). version+1, audit.
- 무시 / 확인(자동 정리 항목) / 다시 열기
- 일괄: 선택한 항목 또는 현재 규칙 전체를 무시·확인
해결 기록: resolution('applied'|'ignored'|'acknowledged'), resolved_by, resolved_at + audit_log(entity='data_issue').
"""
from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any, Callable

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from sqlalchemy import func, select
from werkzeug.routing import BuildError

from app.auth.roles import current_actor, current_role, require_role
from app.db import get_session
from app.excel import cleaning as C
from app.excel.common import to_date
from app.models import Agent, DataIssue, ImportBatch, LedgerEntry, Patent, model_to_dict
from app.models._common import now
from app.services import audit

bp = Blueprint("issues", __name__, url_prefix="/issues")

PAGE_SIZE = 50
RESOLUTION_LABELS = {"applied": "적용", "ignored": "무시", "acknowledged": "확인", "fixed": "수정됨"}


# ───────────────────────── 값 적용 규칙 ─────────────────────────
def _text(v: str) -> str | None:
    return C.clean_str(v)


def _date(v: str) -> date | None:
    d = to_date(v, allow_serial=False)
    if d is None:
        raise ValueError("날짜 형식이 아닙니다 (예: 2024-05-01, 2024.05.01)")
    return d


def _int(v: str) -> int | None:
    n = C.parse_int(v)
    if n is None:
        raise ValueError("숫자가 아닙니다")
    return n


def _money(v: str) -> int | None:
    n = C.money(v)
    if n is None:
        raise ValueError("금액이 아닙니다")
    return n


def _status(v: str) -> str:
    s = C.normalize_status(v)
    if s not in C.STATUSES:
        raise ValueError(f"상태 목록에 없는 값입니다: {', '.join(C.STATUSES)}")
    return s


def _country(v: str) -> str:
    s = C.normalize_country(v)
    if s is None:
        raise ValueError("국가를 입력하세요")
    return s


def _kind(v: str) -> str:
    s = C.normalize_kind(v)
    if s not in C.KINDS:
        raise ValueError(f"구분 목록에 없는 값입니다: {', '.join(C.KINDS)}")
    return s


# (entity, 엑셀 열) → (DB 필드, 화면 이름, 변환기)
APPLIERS: dict[tuple[str, str], tuple[str, str, Callable[[str], Any]]] = {
    ("patent", "B"): ("mgmt_no", "관리번호", _text),
    ("patent", "D"): ("status", "상태", _status),
    ("patent", "E"): ("filed_date", "출원일", _date),
    ("patent", "F"): ("app_no", "출원번호", _text),
    ("patent", "G"): ("reg_date", "등록일", _date),
    ("patent", "H"): ("reg_no", "등록번호", _text),
    ("patent", "J"): ("agent_name", "대리인", _text),
    ("patent", "K"): ("country", "국가", _country),
    ("patent", "M"): ("title", "발명의명칭", _text),
    ("patent", "N"): ("family_raw", "원천특허", _text),
    ("patent", "Q"): ("business_unit", "사업부", _text),
    ("patent", "Y"): ("abandon_date", "포기/소멸일", _date),
    ("ledger_entry", "A"): ("written_date", "작성일", _date),
    ("ledger_entry", "B"): ("no", "NO", _int),
    ("ledger_entry", "C"): ("agent_text", "대리인", _text),
    ("ledger_entry", "D"): ("kind", "권리", _kind),
    ("ledger_entry", "E"): ("status_at", "상태", _status),
    ("ledger_entry", "K"): ("total", "합계", _money),
    ("ledger_entry", "L"): ("paid_date", "입금일", _date),
}


def applier_for(issue: DataIssue) -> tuple[str, str, Callable[[str], Any]] | None:
    if issue.entity_id is None or not issue.col:
        return None
    return APPLIERS.get((issue.entity or "", issue.col))


def suggestion_ok(issue: DataIssue) -> bool:
    """제안값을 그대로 적용할 수 있는가."""
    ap = applier_for(issue)
    if ap is None or issue.suggested in (None, ""):
        return False
    try:
        ap[2](issue.suggested)
        return True
    except ValueError:
        return False


def _safe_url(endpoint: str, **kw: Any) -> str | None:
    try:
        return url_for(endpoint, **kw)
    except BuildError:
        return None


def edit_url(issue: DataIssue, cache: dict) -> str | None:
    """'직접 수정' 링크."""
    if issue.entity_id is None:
        return None
    if issue.entity == "patent":
        return _safe_url("patents.detail", pid=issue.entity_id)
    if issue.entity == "agent":
        return _safe_url("agents.detail", agent_id=issue.entity_id)
    if issue.entity == "person":
        return _safe_url("people.detail", person_id=issue.entity_id)
    if issue.entity == "ledger_entry":
        e = cache.get(issue.entity_id)
        if e is None:
            return _safe_url("ledger.index")
        return _safe_url("ledger.index", tab=e.ledger, kind=e.kind or None,
                         q=str(e.no) if e.no is not None else (e.content or None))
    return None


def _actor() -> str:
    return current_actor() or current_role()


def _resolve(s, issue: DataIssue, resolution: str) -> None:
    old = issue.resolution
    issue.resolution = resolution
    issue.resolved_by = _actor()
    issue.resolved_at = now()
    audit.log(s, "data_issue", issue.id, "resolve", field="resolution", old=old, new=resolution,
              batch_id=issue.batch_id)


def _filters() -> dict[str, Any]:
    a = request.values
    sev = a.get("severity", "review")
    state = a.get("state", "open")
    return {
        "severity": sev if sev in ("review", "auto_fixed", "all") else "review",
        "state": state if state in ("open", "resolved", "all") else "open",
        "rule": (a.get("rule") or "").strip() or None,
        "batch": C.parse_int(a.get("batch")) if a.get("batch") else None,
        "entity": (a.get("entity") or "").strip() or None,
    }


def _apply_filters(stmt, f: dict[str, Any], *, rule: bool = True):
    if f["severity"] != "all":
        stmt = stmt.where(DataIssue.severity == f["severity"])
    if f["state"] == "open":
        stmt = stmt.where(DataIssue.resolved_at.is_(None))
    elif f["state"] == "resolved":
        stmt = stmt.where(DataIssue.resolved_at.is_not(None))
    if f["batch"]:
        stmt = stmt.where(DataIssue.batch_id == f["batch"])
    if f["entity"]:
        stmt = stmt.where(DataIssue.entity == f["entity"])
    if rule and f["rule"]:
        stmt = stmt.where(DataIssue.rule_code == f["rule"])
    return stmt


def _back(f: dict[str, Any] | None = None):
    f = f or _filters()
    page = request.values.get("page")
    args = {k: v for k, v in f.items() if v is not None}
    if page:
        args["page"] = page
    return redirect(url_for(".index", **args))


# ───────────────────────── 화면 ─────────────────────────
@bp.get("/")
@require_role("admin")
def index():
    """데이터 점검 첫 화면."""
    s = get_session()
    f = _filters()
    groups = s.execute(
        _apply_filters(select(DataIssue.rule_code, DataIssue.severity, func.count()), f, rule=False)
        .group_by(DataIssue.rule_code, DataIssue.severity).order_by(func.count().desc())
    ).all()
    groups = [{"rule_code": r, "severity": sev, "count": n, "label": C.RULE_LABELS.get(r, (r, ""))[0],
               "help": C.RULE_LABELS.get(r, ("", ""))[1]} for r, sev, n in groups]
    total = s.scalar(_apply_filters(select(func.count()).select_from(DataIssue), f)) or 0
    pages = max(1, math.ceil(total / PAGE_SIZE))
    page = min(max(1, C.parse_int(request.args.get("page")) or 1), pages)
    items = s.scalars(
        _apply_filters(select(DataIssue), f)
        .order_by(DataIssue.rule_code, DataIssue.sheet, DataIssue.row, DataIssue.id)
        .offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)
    ).all()

    # 연결 대상 표시용
    pids = {i.entity_id for i in items if i.entity == "patent" and i.entity_id}
    lids = {i.entity_id for i in items if i.entity == "ledger_entry" and i.entity_id}
    patents = {p.id: p for p in s.scalars(select(Patent).where(Patent.id.in_(pids)))} if pids else {}
    ledgers = {e.id: e for e in s.scalars(select(LedgerEntry).where(LedgerEntry.id.in_(lids)))} if lids else {}
    rows = []
    for i in items:
        ap = applier_for(i)
        target = None
        current = None
        if i.entity == "patent" and i.entity_id in patents:
            p = patents[i.entity_id]
            target = f"{p.label}" + (" (삭제됨)" if p.deleted_at else "")
            if ap:
                current = getattr(p, ap[0])
        elif i.entity == "ledger_entry" and i.entity_id in ledgers:
            e = ledgers[i.entity_id]
            target = f"{'출원' if e.ledger == 'APP' else '등록'} 원장 · {e.kind or '?'} #{e.no if e.no is not None else '?'}"
            if ap:
                current = getattr(e, ap[0])
        rows.append({
            "issue": i, "target": target, "field_label": ap[1] if ap else None,
            "current": current.isoformat() if isinstance(current, (date, datetime)) else current,
            "can_apply": ap is not None and i.resolved_at is None,
            "suggest_ok": suggestion_ok(i),
            "edit_url": edit_url(i, ledgers),
        })

    counts = dict(s.execute(
        select(DataIssue.severity, func.count()).where(DataIssue.resolved_at.is_(None)).group_by(DataIssue.severity)
    ).all())
    resolved_n = s.scalar(select(func.count()).select_from(DataIssue).where(DataIssue.resolved_at.is_not(None))) or 0
    batches = s.scalars(select(ImportBatch).where(ImportBatch.id.in_(
        select(DataIssue.batch_id).distinct())).order_by(ImportBatch.id.desc())).all()
    return render_template(
        "issues/index.html", title="데이터 점검", f=f, groups=groups, rows=rows, total=total,
        page=page, pages=pages, counts=counts, resolved_n=resolved_n, batches=batches,
        rule_labels=C.RULE_LABELS, resolution_labels=RESOLUTION_LABELS,
        imports_url=_safe_url("imports.index"),
    )


@bp.post("/<int:issue_id>/apply")
@require_role("admin")
def apply(issue_id: int):
    """제안값(또는 입력값)을 대상 필드에 적용하고 이슈를 해결 처리."""
    s = get_session()
    issue = s.get(DataIssue, issue_id) or abort(404)
    ap = applier_for(issue)
    if ap is None:
        flash("이 항목은 자동 적용을 지원하지 않습니다. '직접 수정'으로 고치세요.", "warning")
        return _back()
    field, label, conv = ap
    raw = request.form.get("value")
    raw = issue.suggested if raw is None else raw
    try:
        value = conv(raw or "")
    except ValueError as e:
        flash(f"{label}: {e}", "error")
        return _back()
    model = Patent if issue.entity == "patent" else LedgerEntry
    obj = s.get(model, issue.entity_id)
    if obj is None:
        flash("대상 행이 삭제되어 적용할 수 없습니다. 무시 처리하세요.", "error")
        return _back()
    before = model_to_dict(obj)
    setattr(obj, field, value)
    if isinstance(obj, Patent) and field == "agent_name":
        ag = s.scalar(select(Agent).where(func.lower(Agent.name) == (value or "").lower())) if value else None
        obj.agent_id = ag.id if ag else None
    if isinstance(obj, Patent) and field == "reg_date" and value is not None:
        obj.reg_date_raw = None
    if isinstance(obj, LedgerEntry) and field == "total":
        obj.total_only = not any(x is not None for x in (obj.fee, obj.official_fee, obj.remit_fee))
    obj.version = (obj.version or 1) + 1
    audit.diff_and_log(s, model.__tablename__, before, model_to_dict(obj), entity_id=obj.id,
                       action="update", batch_id=issue.batch_id)
    _resolve(s, issue, "applied")
    s.commit()
    flash(f"{label} 값을 적용했습니다.", "success")
    return _back()


@bp.post("/<int:issue_id>/ignore")
@require_role("admin")
def ignore(issue_id: int):
    s = get_session()
    issue = s.get(DataIssue, issue_id) or abort(404)
    _resolve(s, issue, "acknowledged" if issue.severity == "auto_fixed" else "ignored")
    s.commit()
    flash("처리 완료로 표시했습니다.", "success")
    return _back()


@bp.post("/<int:issue_id>/reopen")
@require_role("admin")
def reopen(issue_id: int):
    s = get_session()
    issue = s.get(DataIssue, issue_id) or abort(404)
    old = issue.resolution
    issue.resolution = issue.resolved_by = issue.resolved_at = None
    audit.log(s, "data_issue", issue.id, "reopen", field="resolution", old=old, new=None, batch_id=issue.batch_id)
    s.commit()
    flash("다시 열었습니다.", "info")
    return _back()


@bp.post("/bulk")
@require_role("admin")
def bulk():
    """선택 항목(ids) 또는 현재 필터+규칙 전체(scope=rule)를 무시/확인 처리."""
    s = get_session()
    f = _filters()
    scope = request.form.get("scope", "selected")
    if scope == "rule":
        if not f["rule"]:
            flash("규칙을 먼저 고르세요.", "error")
            return _back(f)
        stmt = _apply_filters(select(DataIssue), f).where(DataIssue.resolved_at.is_(None))
        targets = s.scalars(stmt).all()
    else:
        ids = [C.parse_int(x) for x in request.form.getlist("ids")]
        ids = [i for i in ids if i]
        if not ids:
            flash("처리할 항목을 선택하세요.", "warning")
            return _back(f)
        targets = s.scalars(select(DataIssue).where(DataIssue.id.in_(ids), DataIssue.resolved_at.is_(None))).all()
    for issue in targets:
        _resolve(s, issue, "acknowledged" if issue.severity == "auto_fixed" else "ignored")
    s.commit()
    flash(f"{len(targets)}건을 처리 완료로 표시했습니다.", "success")
    return _back(f)
