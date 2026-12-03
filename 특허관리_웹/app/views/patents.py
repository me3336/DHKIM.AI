"""특허 목록 · 상세 · 편집 · 첨부 (WP3).

목록 데이터는 /api/patents (app/views/api.py) 가 JSON 으로 주고, 이 모듈은 화면·내보내기·편집을 맡는다.
모든 템플릿 컨텍스트의 비용·포상금액·기한 값은 ``patents_lib.strip_for_role`` 을 거친 dict 로 넘긴다.
"""
from __future__ import annotations

import hashlib
import io
import json
import mimetypes
from datetime import date, datetime
from pathlib import Path
from typing import Any

from flask import (
    Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, send_file, url_for,
)
from sqlalchemy import update

from app.auth.roles import (
    ROLE_ADMIN, ROLE_FINANCE, current_actor, current_role, has_role, is_masked_key, require_role,
)
from app.db import get_session
from app.models import (
    CLOSED_STATUSES, KINDS, STATUSES, Agent, Attachment, AuditLog, DeadlineAck, Patent, model_to_dict,
)
from app.excel.common import safe_cell
from app.models._common import now
from app.services import audit
from app.views import patents_lib as lib

bp = Blueprint("patents", __name__, url_prefix="/patents")

_xl_safe = safe_cell  # 엑셀 수식 주입 방지 (공통 헬퍼 app.excel.common.safe_cell)


# ───────────────────────── 상수 ─────────────────────────
ATTACH_CATEGORIES = ("등록증", "명세서", "기타")
ATTACH_MAX_BYTES = 50 * 1024 * 1024
ATTACH_MIME: dict[str, str] = {
    "pdf": "application/pdf",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "hwp": "application/x-hwp",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "zip": "application/zip",
}
INLINE_EXTS = {"pdf", "jpg", "jpeg", "png"}
ACK_STATES = ("납부완료", "포기예정", "검토중")

FIELD_LABELS: dict[str, str] = {
    "kind": "구분", "no": "NO", "dup_seq": "중복순번", "mgmt_no": "관리번호", "status": "상태",
    "filed_date": "출원일", "app_no": "출원번호", "reg_date": "등록일", "reg_date_raw": "등록일(원문)",
    "reg_no": "등록번호", "applicants": "출원인", "agent_id": "대리인ID", "agent_name": "대리인",
    "country": "국가", "inventors_raw": "발명자", "title": "명칭", "family_parent_id": "원천특허ID",
    "family_raw": "원천특허", "equipment": "장비", "remark": "IPC/비고", "business_unit": "사업부",
    "reg_cost_override": "등록비용(직접입력)", "override_note": "직접입력 사유", "abandon_date": "포기/소멸일",
    "deleted_at": "삭제일시", "sheet_order": "시트순서", "source_row": "원본행",
}
TEXT_FIELDS = ("mgmt_no", "app_no", "reg_no", "applicants", "agent_name", "country", "inventors_raw", "title",
               "equipment", "remark", "business_unit", "override_note")
DATE_FIELDS = ("filed_date", "reg_date", "abandon_date")


# ───────────────────────── 공통 ─────────────────────────
def _get_patent(pid: int, allow_deleted_admin: bool = True) -> Patent:
    p = get_session().get(Patent, pid)
    if p is None:
        abort(404)
    if p.deleted_at is not None and not (allow_deleted_admin and has_role(ROLE_ADMIN)):
        abort(404)
    return p


def _wants_json() -> bool:
    return request.accept_mimetypes.best == "application/json" or request.headers.get("X-Requested-With") == "fetch"


def _patent_info(p: Patent, role: str) -> dict[str, Any]:
    """템플릿용 기본정보 dict (역할 마스킹)."""
    d = model_to_dict(p)
    d["label"] = p.label
    return lib.strip_for_role(role, d)


# ───────────────────────── 목록 ─────────────────────────
@bp.get("/")
@require_role("viewer")
def index():
    """특허 목록 (Tabulator). 데이터는 /api/patents."""
    role = current_role()
    return render_template(
        "patents/index.html",
        title="특허 목록",
        columns=lib.columns_for(role),
        kind_order=lib.KIND_ORDER,
        band_labels=lib.BAND_LABELS,
        search_fields=lib.SEARCH_FIELDS,
    )


def _export_columns(role: str) -> list[tuple[str, str]]:
    allowed = [(f, t) for f, t, _ in lib.columns_for(role)]
    cols = [c for c in (request.args.get("cols") or "").split(",") if c]
    if cols:
        allowed_map = dict(allowed)
        picked = [(c, allowed_map[c]) for c in cols if c in allowed_map]
        if picked:
            return picked
    return allowed


def _filtered_rows(role: str) -> tuple[list[dict], lib.Filters]:
    f = lib.parse_filters(request.args)
    if f.deleted and not has_role(ROLE_ADMIN, role):
        f.deleted = False
    rows = lib.list_rows(get_session(), role, only_deleted=f.deleted)
    return lib.apply_filters(rows, f), f


def _cell_value(row: dict, field: str) -> Any:
    v = row.get(field)
    if field == "no":
        return row.get("no_label")
    if field == "band":
        if row.get("dday") is None:
            return row.get("deadline_note") or ""
        d = row["dday"]
        return f"D+{-d}" if d < 0 else ("D-DAY" if d == 0 else f"D-{d}")
    return v


@bp.get("/export.xlsx")
@require_role("viewer")
def export_xlsx():
    """현재 보기(필터·열) 그대로 xlsx. viewer 는 비용·기한 열이 없다."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    role = current_role()
    rows, f = _filtered_rows(role)
    cols = _export_columns(role)

    wb = Workbook()
    ws = wb.active
    ws.title = "특허목록"
    ws.append([f"특허 목록 — {f.describe()}"])
    ws.append([f"생성: {datetime.now():%Y-%m-%d %H:%M} · {len(rows)}건"])
    ws["A1"].font = Font(bold=True, size=13)
    ws["A2"].font = Font(color="666666", size=9)
    ws.append([t for _, t in cols])
    hdr_row = 3
    thin = Side(style="thin", color="CBD5E1")
    for i in range(1, len(cols) + 1):
        c = ws.cell(row=hdr_row, column=i)
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1E3A8A")
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = Border(top=thin, bottom=thin, left=thin, right=thin)
    for r in rows:
        out = []
        for fld, _ in cols:
            v = _cell_value(r, fld)
            if fld in ("filed_date", "next_due") and isinstance(v, str) and len(v) == 10:
                try:
                    v = date.fromisoformat(v)
                except ValueError:
                    pass
            if fld == "reg_date" and isinstance(v, str):
                try:
                    v = date.fromisoformat(v)
                except ValueError:
                    pass
            out.append(_xl_safe(v))
        ws.append(out)
    widths = {"no": 7, "title": 48, "kind": 8, "status": 7, "inventors": 22, "applicants": 18, "remark": 18,
              "app_cost": 13, "reg_cost": 13, "agent_name": 14}
    for i, (fld, _) in enumerate(cols, start=1):
        letter = get_column_letter(i)
        ws.column_dimensions[letter].width = widths.get(fld, 12)
        for cell in ws[letter][hdr_row:]:
            if fld in ("app_cost", "reg_cost"):
                cell.number_format = "#,##0"
            elif isinstance(cell.value, date):
                cell.number_format = "yyyy-mm-dd"
    # 합계 행 (비용 열)
    cost_idx = [i for i, (fld, _) in enumerate(cols, start=1) if fld in ("app_cost", "reg_cost")]
    if cost_idx and rows:
        last = hdr_row + len(rows)
        total_row = last + 1
        ws.cell(row=total_row, column=1, value="합계").font = Font(bold=True)
        for i in cost_idx:
            L = get_column_letter(i)
            c = ws.cell(row=total_row, column=i, value=f"=SUM({L}{hdr_row + 1}:{L}{last})")
            c.number_format = "#,##0"
            c.font = Font(bold=True)
    ws.freeze_panes = ws.cell(row=hdr_row + 1, column=3 if len(cols) > 2 else 1)
    if rows:
        ws.auto_filter.ref = f"A{hdr_row}:{get_column_letter(len(cols))}{hdr_row + len(rows)}"

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    name = f"특허목록_{datetime.now():%Y%m%d_%H%M}.xlsx"
    return send_file(buf, as_attachment=True, download_name=name,
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@bp.get("/print")
@require_role("viewer")
def print_view():
    """인쇄용 표 (print.css)."""
    role = current_role()
    rows, f = _filtered_rows(role)
    cols = _export_columns(role)
    return render_template("patents/print.html", title="특허 목록 인쇄", rows=rows, cols=cols,
                           filter_desc=f.describe(), cell_value=_cell_value)


# ───────────────────────── 드로어 · 상세 ─────────────────────────
@bp.get("/<int:pid>/drawer")
@require_role("viewer")
def drawer(pid: int):
    role = current_role()
    s = get_session()
    p = _get_patent(pid)
    ctx: dict[str, Any] = {"p": p, "info": _patent_info(p, role)}
    if has_role(ROLE_FINANCE, role):
        bd = lib.cost_breakdown(s, p)
        ctx["costs"] = lib.costs_for(s, p, bd)
        ctx["deadline"] = lib.deadline_for(s, p)
        ctx["attach_count"] = len(p.attachments)
    return render_template("patents/_drawer.html", **ctx)


def _history_rows(s, p: Patent, role: str) -> list[dict]:
    rows = (
        s.query(AuditLog)
        .filter(AuditLog.entity == "patent", AuditLog.entity_id == str(p.id))
        .order_by(AuditLog.id.desc())
        .limit(300)
        .all()
    )
    out = []
    finance = has_role(ROLE_FINANCE, role)
    for a in rows:
        if not finance and a.field and is_masked_key(a.field):
            continue
        old, new = a.old, a.new
        if not finance and (a.field is None or a.action == "deadline_ack"):
            old = new = None      # create/delete 전체 JSON 에 비용 값이 들어 있으므로 viewer 에겐 숨긴다
        out.append({"ts": a.ts, "role": a.role, "actor": a.actor_name, "host": a.hostname or a.client_ip,
                    "action": a.action, "field": FIELD_LABELS.get(a.field or "", a.field), "old": old, "new": new})
    return out


@bp.get("/<int:pid>")
@require_role("viewer")
def detail(pid: int):
    role = current_role()
    s = get_session()
    p = _get_patent(pid)
    children = (s.query(Patent).filter(Patent.family_parent_id == p.id, Patent.deleted_at.is_(None))
                .order_by(Patent.no).all())
    rewards = lib.strip_for_role(role, [
        {"type": r.type, "status": r.status, "amount": r.amount, "paid_date": r.paid_date, "paid_raw": r.paid_raw,
         "person": r.person.name if r.person else None, "note": r.note}
        for r in sorted(p.rewards, key=lambda r: (r.type != "APP", r.id))
    ])
    ctx: dict[str, Any] = {
        "title": f"{p.label} · {p.title or '(명칭 없음)'}",
        "p": p,
        "info": _patent_info(p, role),
        "children": children,
        "inventors": list(p.inventors),
        "rewards": rewards,
        "history": _history_rows(s, p, role),
        "categories": ATTACH_CATEGORIES,
        "ack_states": ACK_STATES,
        "max_mb": ATTACH_MAX_BYTES // (1024 * 1024),
        "allowed_exts": sorted(ATTACH_MIME),
    }
    if has_role(ROLE_FINANCE, role):
        bd = lib.cost_breakdown(s, p)
        ctx["breakdown"] = bd
        ctx["costs"] = lib.costs_for(s, p, bd)
        ctx["deadline"] = lib.deadline_for(s, p)
        ctx["acks"] = (s.query(DeadlineAck).filter_by(patent_id=p.id)
                       .order_by(DeadlineAck.due_date.desc(), DeadlineAck.id.desc()).all())
        ctx["schedule"] = lib.deadline_schedule(s, p, ctx["acks"])
        ctx["attachments"] = sorted(p.attachments, key=lambda a: a.id, reverse=True)
    if has_role(ROLE_ADMIN, role) and p.raw_json:
        try:
            raw = json.loads(p.raw_json)
        except ValueError:
            raw = {"raw_json": p.raw_json}
        ctx["raw"] = raw
    return render_template("patents/detail.html", **ctx)


# ───────────────────────── 편집 ─────────────────────────
def _form_context(p: Patent | None, values: dict | None = None, errors: dict | None = None, **extra) -> dict:
    s = get_session()
    agents = [a.name for a in s.query(Agent).order_by(Agent.name)]
    kinds = list(lib.KIND_ORDER) + [k for k in KINDS if k not in lib.KIND_ORDER]
    suggestions = {k: lib.suggest_no(s, k) for k in kinds}
    if values is None:
        values = {}
        if p is not None:
            values = model_to_dict(p)
            values["family_no"] = p.family_parent.no if p.family_parent is not None else ""
    return {"p": p, "v": values, "errors": errors or {}, "kinds": kinds, "statuses": STATUSES,
            "agents": agents, "suggestions": suggestions, **extra}


def _parse_date(raw: str | None) -> tuple[date | None, bool]:
    raw = (raw or "").strip()
    if not raw:
        return None, True
    try:
        return date.fromisoformat(raw), True
    except ValueError:
        return None, False


def _parse_form(form, p: Patent | None) -> tuple[dict[str, Any], dict[str, str]]:
    """폼 → (값 dict, 오류 dict)."""
    s = get_session()
    v: dict[str, Any] = {}
    err: dict[str, str] = {}
    kind = (form.get("kind") or "").strip()
    if kind not in KINDS:
        err["kind"] = "구분을 선택하세요."
    v["kind"] = kind
    try:
        v["no"] = int((form.get("no") or "").strip())
        if v["no"] <= 0:
            raise ValueError
    except ValueError:
        v["no"] = form.get("no")
        err["no"] = "NO 는 1 이상의 정수여야 합니다."
    try:
        v["dup_seq"] = int((form.get("dup_seq") or "0").strip() or 0)
    except ValueError:
        v["dup_seq"] = 0
    status = (form.get("status") or "").strip() or None
    if status and status not in STATUSES:
        err["status"] = "알 수 없는 상태입니다."
    v["status"] = status
    for fld in TEXT_FIELDS:
        val = (form.get(fld) or "").strip()
        v[fld] = val or None
    if not v.get("title"):
        err["title"] = "명칭을 입력하세요."
    for fld in DATE_FIELDS:
        d, ok = _parse_date(form.get(fld))
        if not ok:
            err[fld] = "날짜 형식(YYYY-MM-DD)이 아닙니다."
        v[fld] = d
    ov = (form.get("reg_cost_override") or "").replace(",", "").strip()
    if ov:
        try:
            v["reg_cost_override"] = int(float(ov))
        except ValueError:
            err["reg_cost_override"] = "숫자만 입력하세요."
            v["reg_cost_override"] = ov
    else:
        v["reg_cost_override"] = None
    # 원천특허 (같은 구분의 NO)
    fam = (form.get("family_no") or "").strip()
    v["family_no"] = fam
    v["family_parent_id"] = None
    if fam:
        try:
            fno = int(fam.rstrip("번"))
            parent = (s.query(Patent).filter(Patent.kind == kind, Patent.no == fno)
                      .order_by(Patent.dup_seq).first())
            if parent is None:
                err["family_no"] = f"{kind} NO {fno} 이(가) 없습니다."
            elif p is not None and parent.id == p.id:
                err["family_no"] = "자기 자신을 원천특허로 지정할 수 없습니다."
            else:
                v["family_parent_id"] = parent.id
                v["family_raw"] = f"{fno}번"
        except ValueError:
            err["family_no"] = "원천특허는 NO 숫자로 입력하세요."
    else:
        v["family_raw"] = None
    # 자연키 중복
    if "kind" not in err and "no" not in err:
        q = s.query(Patent).filter(Patent.kind == kind, Patent.no == v["no"], Patent.dup_seq == v["dup_seq"])
        if p is not None:
            q = q.filter(Patent.id != p.id)
        other = q.first()
        if other is not None:
            msg = f"{other.label} 이(가) 이미 있습니다"
            err["no"] = msg + (" (삭제된 항목)." if other.deleted_at else ".")
    # 상태 → 포기/소멸/취소/말소이면 포기일 자동
    if status in CLOSED_STATUSES and v.get("abandon_date") is None and "abandon_date" not in err:
        v["abandon_date"] = date.today()
        v["_abandon_autofilled"] = True
    return v, err


def _apply_values(p: Patent, v: dict[str, Any]) -> None:
    s = get_session()
    for fld in ("kind", "no", "dup_seq", "status", *TEXT_FIELDS, *DATE_FIELDS, "reg_cost_override",
                "family_parent_id", "family_raw"):
        setattr(p, fld, v.get(fld))
    if v.get("reg_date") is not None:
        p.reg_date_raw = None
    # 대리인 연결
    agent = s.query(Agent).filter(Agent.name == p.agent_name).first() if p.agent_name else None
    p.agent_id = agent.id if agent else None


@bp.route("/new", methods=["GET", "POST"])
@require_role("admin")
def new():
    s = get_session()
    if request.method == "GET":
        kind = request.args.get("kind") if request.args.get("kind") in KINDS else "특허"
        v = {"kind": kind, "no": lib.suggest_no(s, kind), "dup_seq": 0, "status": "출원",
             "applicants": None, "country": "한국"}
        return render_template("patents/edit.html", title="새 특허 등록", **_form_context(None, v))
    v, err = _parse_form(request.form, None)
    if err:
        return render_template("patents/edit.html", title="새 특허 등록", **_form_context(None, v, err)), 400
    p = Patent(version=1)
    _apply_values(p, v)
    s.add(p)
    s.flush()
    audit.diff_and_log(s, "patent", None, model_to_dict(p), entity_id=p.id)
    inv_ok = lib.sync_inventors(s, p) if p.inventors_raw else True
    s.commit()
    flash(f"{p.label} 을(를) 등록했습니다." + ("" if inv_ok else " (발명자 연결은 발명자 기능 준비 후 반영됩니다)"),
          "success")
    return redirect(url_for("patents.detail", pid=p.id))


@bp.route("/<int:pid>/edit", methods=["GET", "POST"])
@require_role("admin")
def edit(pid: int):
    s = get_session()
    p = _get_patent(pid)
    title = f"{p.label} 편집"
    if request.method == "GET":
        return render_template("patents/edit.html", title=title, **_form_context(p))
    v, err = _parse_form(request.form, p)
    try:
        sent_version = int(request.form.get("version") or 0)
    except ValueError:
        sent_version = 0
    if sent_version != p.version:
        return _conflict(p, v)
    if err:
        return render_template("patents/edit.html", title=title, **_form_context(p, v, err)), 400

    before = model_to_dict(p)
    # 원자적 버전 증가 (동시 저장 경쟁 방지)
    res = s.execute(update(Patent).where(Patent.id == p.id, Patent.version == sent_version)
                    .values(version=sent_version + 1).execution_options(synchronize_session=False))
    if res.rowcount != 1:
        s.rollback()
        s.refresh(p)
        return _conflict(p, v)
    p.version = sent_version + 1
    _apply_values(p, v)
    after = model_to_dict(p)
    changed = audit.diff_and_log(s, "patent", before, after, entity_id=p.id)
    inv_ok = True
    if "inventors_raw" in changed:
        inv_ok = lib.sync_inventors(s, p)
    s.commit()
    msg = f"저장했습니다 ({len(changed)}개 항목 변경)." if changed else "변경된 내용이 없습니다."
    if v.get("_abandon_autofilled") and "abandon_date" in changed:
        msg += " 포기/소멸일을 오늘로 채웠습니다."
    if not inv_ok:
        msg += " (발명자 연결은 발명자 기능 준비 후 반영됩니다)"
    flash(msg, "success")
    return redirect(url_for("patents.detail", pid=p.id))


def _fmt(v: Any) -> str:
    if v is None or v == "":
        return ""
    if isinstance(v, date):
        return v.isoformat()
    return str(v)


def _conflict(p: Patent, v: dict[str, Any]):
    """409: 내가 입력한 값과 현재 저장된 값의 차이."""
    current = model_to_dict(p)
    rows = []
    for fld, label in FIELD_LABELS.items():
        if fld not in v or fld in ("agent_id", "family_parent_id", "deleted_at", "sheet_order", "source_row"):
            continue
        mine, cur = _fmt(v.get(fld)), _fmt(current.get(fld))
        if mine != cur:
            rows.append({"label": label, "mine": mine, "current": cur})
    audit_rows = (get_session().query(AuditLog)
                  .filter(AuditLog.entity == "patent", AuditLog.entity_id == str(p.id))
                  .order_by(AuditLog.id.desc()).limit(10).all())
    return render_template("patents/conflict.html", title="수정 충돌", p=p, rows=rows, recent=audit_rows,
                           field_labels=FIELD_LABELS), 409


@bp.post("/<int:pid>/delete")
@require_role("admin")
def delete(pid: int):
    s = get_session()
    p = _get_patent(pid)
    if p.deleted_at is None:
        p.deleted_at = now()
        p.version += 1
        audit.log(s, "patent", p.id, "delete", "deleted_at", None, p.deleted_at)
        s.commit()
        flash(f"{p.label} 을(를) 삭제했습니다. 상세 화면에서 복원할 수 있습니다.", "success")
    return redirect(url_for("patents.index"))


@bp.post("/<int:pid>/restore")
@require_role("admin")
def restore(pid: int):
    s = get_session()
    p = _get_patent(pid)
    if p.deleted_at is not None:
        old = p.deleted_at
        p.deleted_at = None
        p.version += 1
        audit.log(s, "patent", p.id, "restore", "deleted_at", old, None)
        s.commit()
        flash(f"{p.label} 을(를) 복원했습니다.", "success")
    return redirect(url_for("patents.detail", pid=p.id))


# ───────────────────────── 기한 확인 ─────────────────────────
@bp.post("/<int:pid>/deadline-ack")
@require_role("finance")
def deadline_ack(pid: int):
    s = get_session()
    p = _get_patent(pid)
    state = request.form.get("state")
    due, ok = _parse_date(request.form.get("due_date"))
    if state not in ACK_STATES or due is None or not ok:
        flash("납기일과 처리 상태를 확인하세요.", "error")
        return redirect(url_for("patents.detail", pid=p.id) + "#deadline")
    note = (request.form.get("note") or "").strip() or None
    ack = DeadlineAck(patent_id=p.id, due_date=due, state=state, note=note, actor=current_actor())
    s.add(ack)
    audit.log(s, "patent", p.id, "deadline_ack", due.isoformat(), None, state + (f" ({note})" if note else ""))
    s.commit()
    flash(f"{due.isoformat()} 납기를 '{state}'(으)로 기록했습니다.", "success")
    return redirect(url_for("patents.detail", pid=p.id) + "#deadline")


@bp.post("/<int:pid>/deadline-ack/<int:aid>/delete")
@require_role("finance")
def deadline_ack_delete(pid: int, aid: int):
    s = get_session()
    p = _get_patent(pid)
    ack = s.get(DeadlineAck, aid)
    if ack is None or ack.patent_id != p.id:
        abort(404)
    audit.log(s, "patent", p.id, "deadline_ack_cancel", ack.due_date.isoformat(), ack.state, None)
    s.delete(ack)
    s.commit()
    flash("기한 확인 기록을 취소했습니다.", "success")
    return redirect(url_for("patents.detail", pid=p.id) + "#deadline")


# ───────────────────────── 첨부 ─────────────────────────
def _attach_root() -> Path:
    return Path(current_app.config["ATTACH_DIR"]).resolve()


def _attach_path(a: Attachment) -> Path:
    root = _attach_root()
    path = (root / a.stored_path).resolve()
    if root not in path.parents:
        abort(404)
    return path


@bp.get("/<int:pid>/attachments")
@require_role("finance")
def attachments(pid: int):
    p = _get_patent(pid)
    return render_template("patents/_attachments.html", p=p, categories=ATTACH_CATEGORIES,
                           attachments=sorted(p.attachments, key=lambda a: a.id, reverse=True))


@bp.post("/<int:pid>/attachments")
@require_role("finance")
def upload(pid: int):
    """다중 업로드. 같은 특허에 같은 sha256 이 있으면 건너뛴다(중복)."""
    s = get_session()
    p = _get_patent(pid, allow_deleted_admin=False)
    category = request.form.get("category") or "기타"
    if category not in ATTACH_CATEGORIES:
        category = "기타"
    files = [f for f in request.files.getlist("files") if f and f.filename]
    added, dups, errors = [], [], []
    folder = _attach_root() / str(p.id)
    for fs in files:
        name = Path(fs.filename).name
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if ext not in ATTACH_MIME:
            errors.append(f"{name}: 허용되지 않는 형식입니다 ({', '.join(sorted(ATTACH_MIME))}).")
            continue
        data = fs.stream.read(ATTACH_MAX_BYTES + 1)
        if len(data) > ATTACH_MAX_BYTES:
            errors.append(f"{name}: {ATTACH_MAX_BYTES // (1024 * 1024)}MB 를 넘습니다.")
            continue
        if not data:
            errors.append(f"{name}: 빈 파일입니다.")
            continue
        sha = hashlib.sha256(data).hexdigest()
        exists = s.query(Attachment).filter_by(patent_id=p.id, sha256=sha).first()
        if exists is not None:
            dups.append(f"{name} (이미 '{exists.orig_name}' 로 있음)")
            continue
        folder.mkdir(parents=True, exist_ok=True)
        rel = f"{p.id}/{sha}.{ext}"
        target = _attach_root() / rel
        if not target.exists():
            target.write_bytes(data)
        a = Attachment(patent_id=p.id, category=category, orig_name=name[:200], stored_path=rel, sha256=sha,
                       size=len(data), mime=ATTACH_MIME[ext], uploader=current_actor() or current_role())
        s.add(a)
        s.flush()
        audit.log(s, "patent", p.id, "attach", "attachment", None, f"{category}: {name}")
        added.append({"id": a.id, "name": name})
    s.commit()
    result = {"ok": not errors, "added": added, "duplicates": dups, "errors": errors}
    if _wants_json() or request.headers.get("HX-Request"):
        return jsonify(result), (200 if added or dups or not errors else 400)
    for e in errors:
        flash(e, "error")
    if dups:
        flash("중복으로 건너뜀: " + ", ".join(dups), "warning")
    if added:
        flash(f"{len(added)}개 파일을 올렸습니다.", "success")
    return redirect(url_for("patents.detail", pid=p.id) + "#attach")


@bp.get("/<int:pid>/attachments/<int:aid>")
@require_role("finance")
def attachment_file(pid: int, aid: int):
    s = get_session()
    p = _get_patent(pid)
    a = s.get(Attachment, aid)
    if a is None or a.patent_id != p.id:
        abort(404)
    path = _attach_path(a)
    if not path.exists():
        abort(404)
    ext = a.stored_path.rsplit(".", 1)[-1].lower()
    mime = a.mime or ATTACH_MIME.get(ext) or mimetypes.guess_type(a.orig_name)[0] or "application/octet-stream"
    as_attachment = request.args.get("download") == "1" or ext not in INLINE_EXTS
    resp = send_file(path, mimetype=mime, as_attachment=as_attachment, download_name=a.orig_name,
                     max_age=0, conditional=True)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


@bp.post("/<int:pid>/attachments/<int:aid>/delete")
@require_role("admin")
def attachment_delete(pid: int, aid: int):
    s = get_session()
    p = _get_patent(pid)
    a = s.get(Attachment, aid)
    if a is None or a.patent_id != p.id:
        abort(404)
    path = _attach_path(a)
    others = s.query(Attachment).filter(Attachment.stored_path == a.stored_path, Attachment.id != a.id).count()
    audit.log(s, "patent", p.id, "detach", "attachment", f"{a.category}: {a.orig_name}", None)
    s.delete(a)
    s.commit()
    if not others and path.exists():
        try:
            path.unlink()
        except OSError:
            current_app.logger.warning("첨부 파일 삭제 실패: %s", path)
    if _wants_json() or request.headers.get("HX-Request"):
        return jsonify(ok=True, id=aid)
    flash(f"'{a.orig_name}' 을(를) 삭제했습니다.", "success")
    return redirect(url_for("patents.detail", pid=p.id) + "#attach")
