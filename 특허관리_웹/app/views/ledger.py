"""비용 원장 화면 (WP4) — 결제현황(출원·등록) 원장 조회·입력·수정·삭제·내보내기.

엔드포인트 (모두 finance+)
- GET    /ledger/                       화면 (?tab=APP|REG) — 출원(투자·자산)/등록(지급수수료) 원장은 합산하지 않고 탭으로만 분리
- GET    /ledger/data                   JSON 행 목록 (필터: ledger, year, agent, kind, unpaid, q)
- GET    /ledger/entries/<id>           JSON 1건
- POST   /ledger/entries                추가 (JSON)
- PUT    /ledger/entries/<id>           수정 (JSON, version 불일치 → 409)
- DELETE /ledger/entries/<id>           소프트 삭제 (version 불일치 → 409)
- GET    /ledger/patents/search?q=      특허 선택기 자동완성 (NO·명칭·관리번호·출원번호)
- GET    /ledger/export.xlsx            현재 필터 그대로 xlsx

규칙 (DESIGN §3): vat 기본 = round(fee*0.1) (사사오입, 수정 가능),
total = fee + official_fee + remit_fee (total_only 면 직접 입력).
"""
from __future__ import annotations

import io
from copy import copy
import re
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from flask import Blueprint, jsonify, render_template, request, send_file
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.auth.roles import current_role, mask_fields, require_role
from app.db import get_session
from app.excel.common import safe_cell
from app.models import KINDS, LEDGER_LABELS, LEDGERS, Agent, LedgerEntry, Patent, model_to_dict
from app.models._common import now
from app.services import audit
from app.views.agents import match_agent

bp = Blueprint("ledger", __name__, url_prefix="/ledger")

MONEY_FIELDS = ("fee", "vat", "official_fee", "remit_fee", "total")
DATE_FIELDS = ("written_date", "paid_date", "invoice_date", "receipt_date")
TEXT_FIELDS = ("agent_text", "status_at", "content", "note", "markers")
# 출원 원장=투자(특허취득, 자산), 등록 원장=지급수수료(비용). 계정이 달라 "전체" 탭을 두지 않는다.
TABS = {"APP": "출원 원장 · 투자(특허취득)", "REG": "등록 원장 · 지급수수료"}
ANNUITY_AGENT = "지로"   # 특허청 직납

# 엑셀 내보내기 열: (키, 헤더, 너비, 금액여부)
EXPORT_COLUMNS: tuple[tuple[str, str, int, bool], ...] = (
    ("ledger_label", "원장", 7, False),
    ("written_date", "작성일", 11, False),
    ("no", "NO", 6, False),
    ("kind", "권리", 8, False),
    ("title", "명칭", 40, False),
    ("agent_text", "대리인", 12, False),
    ("status_at", "상태", 7, False),
    ("content", "내용", 36, False),
    ("fee", "수임료", 12, True),
    ("vat", "부가세", 11, True),
    ("official_fee", "관납료·연차료", 13, True),
    ("remit_fee", "송금수수료", 11, True),
    ("total", "합계(세액제외)", 14, True),
    ("paid_date", "입금일", 11, False),
    ("invoice_date", "계산서발행일", 12, False),
    ("receipt_date", "영수증발행일", 12, False),
    ("note", "비고", 24, False),
)


class ValidationError(ValueError):
    """입력값 오류 (400)."""


# ───────────────────────── 값 변환 ─────────────────────────
def calc_vat(fee: int | None) -> int | None:
    """부가세 기본값 = fee×0.1 사사오입 (엑셀 ROUND 와 동일)."""
    if fee is None:
        return None
    return int((Decimal(fee) * Decimal("0.1")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def parse_money(v: Any, field: str) -> int | None:
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        raise ValidationError(f"{field}: 숫자가 아닙니다.")
    if isinstance(v, (int, float)):
        return int(round(v))
    t = re.sub(r"[,\s원₩]", "", str(v))
    if t == "":
        return None
    try:
        return int(round(float(t)))
    except ValueError:
        raise ValidationError(f"{field}: 숫자가 아닙니다 ({v}).") from None


def parse_date(v: Any, field: str) -> date | None:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    t = str(v).strip().replace(".", "-").replace("/", "-")
    try:
        return date.fromisoformat(t[:10])
    except ValueError:
        raise ValidationError(f"{field}: 날짜 형식(YYYY-MM-DD)이 아닙니다 ({v}).") from None


def parse_int(v: Any, field: str) -> int | None:
    if v is None or v == "":
        return None
    try:
        return int(str(v).strip())
    except ValueError:
        raise ValidationError(f"{field}: 정수가 아닙니다 ({v}).") from None


def _truthy(v: Any) -> bool:
    return v in (True, 1, "1", "true", "on", "yes", "True")


def annuity_year(filed: date | None, on: date | None = None) -> int | None:
    """연차 번호 = 출원일 기준 경과 연수 + 1 (on 시점)."""
    if not filed:
        return None
    on = on or date.today()
    n = on.year - filed.year - (1 if (on.month, on.day) < (filed.month, filed.day) else 0)
    return max(n + 1, 1)


def annuity_content(no: int | None, n: int | None, kind: str | None = "특허") -> str:
    """연차료 내용 템플릿: '<NO>번 특허 연차료(<n>년차)'."""
    return f"{no if no is not None else ''}번 {kind or '특허'} 연차료({n if n else ''}년차)"


# ───────────────────────── 조회 ─────────────────────────
def _patent_map(s: Session) -> dict[tuple[str, int], Patent]:
    """(kind, no) → 대표 특허(dup_seq 최소)."""
    out: dict[tuple[str, int], Patent] = {}
    for p in s.scalars(select(Patent).where(Patent.deleted_at.is_(None)).order_by(Patent.dup_seq)):
        out.setdefault((p.kind, p.no), p)
    return out


def _filters_from(args) -> dict[str, Any]:
    tab = (args.get("ledger") or args.get("tab") or "").upper()
    return {
        "ledger": tab if tab in LEDGERS else None,
        "year": (args.get("year") or "").strip() or None,
        "agent": (args.get("agent") or "").strip() or None,
        "kind": (args.get("kind") or "").strip() or None,
        "unpaid": _truthy(args.get("unpaid")),
        "q": (args.get("q") or "").strip() or None,
    }


def query_entries(s: Session, f: dict[str, Any]) -> list[dict[str, Any]]:
    """필터 적용한 원장 행 (명칭 조인 포함), 작성일·id 순."""
    stmt = select(LedgerEntry).where(LedgerEntry.deleted_at.is_(None))
    if f.get("ledger"):
        stmt = stmt.where(LedgerEntry.ledger == f["ledger"])
    if f.get("year"):
        stmt = stmt.where(func.strftime("%Y", LedgerEntry.written_date) == f["year"])
    if f.get("kind"):
        stmt = stmt.where(LedgerEntry.kind == f["kind"])
    if f.get("unpaid"):
        stmt = stmt.where(LedgerEntry.paid_date.is_(None))
    if f.get("agent"):
        a = match_agent(s, f["agent"])
        conds = [func.lower(LedgerEntry.agent_text) == f["agent"].lower()]
        if a is not None:
            conds.append(LedgerEntry.agent_id == a.id)
            conds += [func.lower(LedgerEntry.agent_text) == x.lower() for x in [a.name, *(a.aliases or [])]]
        stmt = stmt.where(or_(*conds))
    stmt = stmt.order_by(LedgerEntry.written_date.is_(None), LedgerEntry.written_date, LedgerEntry.id)
    pmap = _patent_map(s)
    rows = []
    q = (f.get("q") or "").lower()
    for e in s.scalars(stmt):
        d = entry_dict(e, pmap)
        if q:
            hay = " ".join(str(d.get(k) or "") for k in ("no", "kind", "title", "agent_text", "content", "note", "markers"))
            if q not in hay.lower():
                continue
        rows.append(d)
    return rows


def entry_dict(e: LedgerEntry, pmap: dict[tuple[str, int], Patent] | None = None) -> dict[str, Any]:
    d = model_to_dict(e, iso=True, exclude=("raw_json",))
    p = (pmap or {}).get((e.kind, e.no)) if pmap is not None else None
    d["title"] = p.title if p else None
    d["patent_ref_id"] = p.id if p else e.patent_id
    d["ledger_label"] = LEDGER_LABELS.get(e.ledger, e.ledger)
    d["total_only"] = bool(e.total_only)
    return d


def _filter_options(s: Session) -> dict[str, Any]:
    years = [y for (y,) in s.execute(
        select(func.strftime("%Y", LedgerEntry.written_date)).where(
            LedgerEntry.deleted_at.is_(None), LedgerEntry.written_date.is_not(None)
        ).distinct().order_by(func.strftime("%Y", LedgerEntry.written_date).desc())
    ) if y]
    texts = sorted({t for (t,) in s.execute(
        select(LedgerEntry.agent_text).where(LedgerEntry.deleted_at.is_(None)).distinct()) if t})
    names = [a.name for a in s.scalars(select(Agent).order_by(Agent.name))]
    agents = list(dict.fromkeys(names + [t for t in texts if not match_agent(s, t)]))
    return {"years": years, "agents": agents, "kinds": list(KINDS)}


# ───────────────────────── 화면·JSON ─────────────────────────
@bp.get("/")
@require_role("finance")
def index():
    """비용 원장 화면 (Tabulator)."""
    s = get_session()
    tab = (request.args.get("tab") or "APP").upper()
    if tab not in TABS:
        tab = "APP"
    return render_template("ledger/index.html", title="비용 원장", tab=tab, tabs=TABS,
                           options=_filter_options(s), filters=_filters_from(request.args),
                           annuity_agent=ANNUITY_AGENT)


@bp.get("/data")
@require_role("finance")
def data():
    s = get_session()
    rows = query_entries(s, _filters_from(request.args))
    totals = {k: sum(int(r.get(k) or 0) for r in rows) for k in MONEY_FIELDS}
    return jsonify(mask_fields(current_role(), {"rows": rows, "count": len(rows), "totals": totals}))


@bp.get("/entries/<int:entry_id>")
@require_role("finance")
def get_entry(entry_id: int):
    s = get_session()
    e = s.get(LedgerEntry, entry_id)
    if e is None or e.deleted_at is not None:
        return jsonify(error="not_found", message="원장 행을 찾을 수 없습니다."), 404
    return jsonify(mask_fields(current_role(), entry_dict(e, _patent_map(s))))


def apply_payload(s: Session, e: LedgerEntry, body: dict[str, Any], *, is_new: bool) -> None:
    """요청 body 를 원장 행에 반영 (부가세·합계 자동계산, 대리인·특허 연결)."""
    if is_new or "ledger" in body:
        led = (body.get("ledger") or "").upper()
        if led not in LEDGERS:
            raise ValidationError("원장 구분(APP/REG)을 선택하세요.")
        e.ledger = led
    if is_new or "kind" in body:
        kind = (body.get("kind") or "").strip() or None
        if kind is not None and kind not in KINDS:
            raise ValidationError(f"권리 구분이 올바르지 않습니다: {kind}")
        e.kind = kind
    if is_new or "no" in body:
        e.no = parse_int(body.get("no"), "NO")
    for f in DATE_FIELDS:
        if is_new or f in body:
            setattr(e, f, parse_date(body.get(f), f))
    for f in TEXT_FIELDS:
        if is_new or f in body:
            v = body.get(f)
            setattr(e, f, (str(v).strip() or None) if v is not None else None)
    if is_new or "total_only" in body:
        e.total_only = _truthy(body.get("total_only"))
    for f in ("fee", "official_fee", "remit_fee"):
        if is_new or f in body:
            setattr(e, f, parse_money(body.get(f), f))
    # 부가세: 값이 오면 그대로, 비어 있으면 수임료×0.1
    vat_given = parse_money(body.get("vat"), "vat") if "vat" in body else None
    if vat_given is not None:
        e.vat = vat_given
    elif is_new or "vat" in body or "fee" in body:
        e.vat = calc_vat(e.fee)
    # 합계
    if e.total_only:
        if is_new or "total" in body:
            e.total = parse_money(body.get("total"), "total")
        if e.total is None:
            raise ValidationError("'합계만' 행은 합계 금액을 입력하세요.")
    else:
        e.total = (e.fee or 0) + (e.official_fee or 0) + (e.remit_fee or 0)
    # 대리인·특허 연결 (참고용)
    a = match_agent(s, e.agent_text)
    e.agent_id = a.id if a else None
    p = _patent_map(s).get((e.kind, e.no)) if e.kind and e.no is not None else None
    e.patent_id = p.id if p else None


def _body() -> dict[str, Any]:
    body = request.get_json(silent=True)
    if body is None:
        body = request.form.to_dict()
    return body if isinstance(body, dict) else {}


def _conflict(e: LedgerEntry):
    return jsonify(error="conflict", message="다른 사용자가 먼저 수정했습니다. 새로고침 후 다시 시도하세요.",
                   current=mask_fields(current_role(), entry_dict(e, {}))), 409


@bp.post("/entries")
@require_role("finance")
def create_entry():
    s = get_session()
    e = LedgerEntry(version=1)
    try:
        apply_payload(s, e, _body(), is_new=True)
    except ValidationError as err:
        return jsonify(error="invalid", message=str(err)), 400
    s.add(e)
    s.flush()
    audit.diff_and_log(s, "ledger_entry", None, model_to_dict(e))
    s.commit()
    return jsonify(ok=True, entry=entry_dict(e, _patent_map(s))), 201


@bp.put("/entries/<int:entry_id>")
@require_role("finance")
def update_entry(entry_id: int):
    s = get_session()
    e = s.get(LedgerEntry, entry_id)
    if e is None or e.deleted_at is not None:
        return jsonify(error="not_found", message="원장 행을 찾을 수 없습니다."), 404
    body = _body()
    if parse_int(body.get("version"), "version") != e.version:
        return _conflict(e)
    before = model_to_dict(e)
    try:
        apply_payload(s, e, body, is_new=False)
    except ValidationError as err:
        s.rollback()
        return jsonify(error="invalid", message=str(err)), 400
    changed = audit.changed_fields(before, model_to_dict(e))
    if changed:
        e.version = (e.version or 1) + 1
        e.updated_at = now()
        audit.diff_and_log(s, "ledger_entry", before, model_to_dict(e))
    s.commit()
    return jsonify(ok=True, changed=changed, entry=entry_dict(e, _patent_map(s)))


@bp.delete("/entries/<int:entry_id>")
@require_role("finance")
def delete_entry(entry_id: int):
    """소프트 삭제 (deleted_at). body/쿼리의 version 이 있으면 확인."""
    s = get_session()
    e = s.get(LedgerEntry, entry_id)
    if e is None or e.deleted_at is not None:
        return jsonify(error="not_found", message="원장 행을 찾을 수 없습니다."), 404
    ver = _body().get("version", request.args.get("version"))
    if ver not in (None, "") and parse_int(ver, "version") != e.version:
        return _conflict(e)
    e.deleted_at = now()
    e.version = (e.version or 1) + 1
    audit.log(s, "ledger_entry", e.id, "delete", field="deleted_at", old=None, new=e.deleted_at)
    s.commit()
    return jsonify(ok=True, id=e.id)


@bp.get("/patents/search")
@require_role("finance")
def patent_search():
    """특허 선택기 자동완성. 숫자면 NO 일치 우선, 그 외 명칭·관리번호·출원번호 부분일치."""
    s = get_session()
    q = (request.args.get("q") or "").strip()
    kind = (request.args.get("kind") or "").strip() or None
    if not q:
        return jsonify(items=[])
    base = select(Patent).where(Patent.deleted_at.is_(None))
    if kind:
        base = base.where(Patent.kind == kind)
    found: list[Patent] = []
    if q.isdigit():
        found += list(s.scalars(base.where(Patent.no == int(q)).order_by(Patent.kind, Patent.dup_seq)))
    like = f"%{q}%"
    for p in s.scalars(base.where(or_(Patent.title.like(like), Patent.mgmt_no.like(like),
                                      Patent.app_no.like(like))).order_by(Patent.kind, Patent.no).limit(30)):
        if p not in found:
            found.append(p)
    today = date.today()
    items = [{
        "id": p.id, "kind": p.kind, "no": p.no, "dup_seq": p.dup_seq, "title": p.title, "status": p.status,
        "country": p.country, "agent_name": p.agent_name,
        "filed_date": p.filed_date.isoformat() if p.filed_date else None,
        "reg_date": p.reg_date.isoformat() if p.reg_date else None,
        "annuity_year": annuity_year(p.filed_date, today),
    } for p in found[:20]]
    return jsonify(items=items)


@bp.get("/export.xlsx")
@require_role("finance")
def export_xlsx():
    """현재 보기(필터) 그대로 xlsx 내보내기."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    s = get_session()
    f = _filters_from(request.args)
    rows = query_entries(s, f)
    wb = Workbook()
    ws = wb.active
    ws.title = {"APP": "출원원장", "REG": "등록원장"}.get(f.get("ledger") or "", "원장")
    head_fill = PatternFill("solid", fgColor="DCE6F1")
    thin = Side(style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    for ci, (_, label, width, _) in enumerate(EXPORT_COLUMNS, start=1):
        c = ws.cell(row=1, column=ci, value=label)
        c.font = Font(bold=True)
        c.fill = head_fill
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = border
        ws.column_dimensions[get_column_letter(ci)].width = width
    # 열별 서식은 첫 데이터 행에서 한 번만 만들고 이후 행은 StyleArray 를 복사한다
    # (셀마다 Border/number_format 을 새로 지정하면 1,700행에서 1초 이상 걸림).
    protos: dict[int, Any] = {}
    for ri, r in enumerate(rows, start=2):
        for ci, (key, _, _, is_money) in enumerate(EXPORT_COLUMNS, start=1):
            v = r.get(key)
            if key in DATE_FIELDS and v:
                v = date.fromisoformat(v)
            else:
                v = safe_cell(v)  # 엑셀 수식 주입 방지 (내용·비고 등 사용자 입력)
            c = ws.cell(row=ri, column=ci, value=v)
            proto = protos.get(ci)
            if proto is not None:
                c._style = copy(proto)
                continue
            c.border = border
            if is_money:
                c.number_format = "#,##0"
            elif key in DATE_FIELDS:
                c.number_format = "yyyy-mm-dd"
            protos[ci] = c._style
    tr = len(rows) + 2
    ws.cell(row=tr, column=1, value="합계").font = Font(bold=True)
    for ci, (key, _, _, is_money) in enumerate(EXPORT_COLUMNS, start=1):
        if is_money:
            col = get_column_letter(ci)
            c = ws.cell(row=tr, column=ci, value=f"=SUM({col}2:{col}{tr - 1})" if rows else 0)
            c.number_format = "#,##0"
            c.font = Font(bold=True)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(EXPORT_COLUMNS))}{max(tr - 1, 1)}"
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    name = f"비용원장_{ws.title}_{date.today():%Y%m%d}.xlsx"
    return send_file(buf, as_attachment=True, download_name=name,
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
